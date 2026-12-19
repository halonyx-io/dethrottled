"""Private bytes-only child supervision shared by heavy extraction workers.

Every job runs in its own child process, killed (with its process group) on a
deadline, a client disconnect or cancellation, and never reused: one document
cannot leak memory or state into the next.

A worker whose child spends most of its time starting up (imports and model
loading) can ask for a pre-warmed child (``prewarm=True``). The child is then
started with ``--serve``: it loads, writes ``READY`` on a line of its own, reads
one job as a JSON line on stdin, answers it and exits, exactly like a cold
child. The difference is only when it starts: after each job the runner starts
the next child straight away, so the following job finds it loaded. A spare
nobody uses is stopped after ``WORKER_WARM_SECONDS`` (default 180; 0 turns
pre-warming off), so an idle worker returns to its small parent footprint. The
first job after a quiet spell starts its child cold, as before.
"""

import asyncio
import json
import os
import signal
import sys
import tempfile
import time

from fastapi import HTTPException, Request

READY = b"READY\n"


def _warm_seconds():
    try:
        return max(0.0, float(os.getenv("WORKER_WARM_SECONDS", "180")))
    except ValueError:
        return 180.0


class Runner:
    def __init__(self, program, timeout=180, suffix=".bin", max_bytes=50 * 1024 * 1024,
                 prewarm=False, warm_seconds=None):
        self.program, self.timeout, self.suffix, self.max_bytes = (
            program,
            timeout,
            suffix,
            max_bytes,
        )
        self.busy = False
        self.pid = None
        self.counts = dict(completed=0, failed=0, timed_out=0, cancelled=0, rejected=0)
        self.started = None
        self.prewarm = prewarm
        if not prewarm:
            warm_seconds = 0
        elif warm_seconds is None:
            warm_seconds = _warm_seconds()
        self.warm_seconds = warm_seconds
        self.spare = None
        self._expiry = None
        if prewarm:
            self.counts.update(warm_starts=0, cold_starts=0, spares_expired=0)

    def metrics(self):
        out = {
            **self.counts,
            "active": int(self.busy),
            "child_pid": self.pid,
            "active_seconds": round(time.monotonic() - self.started, 2) if self.started else 0,
            "deadline_seconds": self.timeout,
            "max_input_bytes": self.max_bytes,
        }
        if self.prewarm:
            out["warm_seconds"] = self.warm_seconds
            out["spare"] = "standby" if self._spare_alive() else "none"
        return out

    # ------------------------------------------------------------ children

    async def _spawn(self, source=None, options=None):
        if self.prewarm:
            args, stdin = ("--serve",), asyncio.subprocess.PIPE
        else:
            args, stdin = (source, json.dumps(options or {})), None
        return await asyncio.create_subprocess_exec(
            sys.executable,
            self.program,
            *args,
            stdin=stdin,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )

    @staticmethod
    async def _kill(process):
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        await asyncio.shield(process.wait())

    def _spare_alive(self):
        return self.spare is not None and self.spare.returncode is None

    async def _take_spare(self):
        """The waiting child, if it is still alive; it may still be loading."""
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        spare, self.spare = self.spare, None
        if spare is not None and spare.returncode is None:
            return spare
        if spare is not None:
            await self._kill(spare)
        return None

    async def _start_spare(self):
        if not self.prewarm or self.warm_seconds <= 0 or self.spare is not None:
            return
        try:
            self.spare = await self._spawn()
        except OSError:
            self.spare = None
            return
        self._expiry = asyncio.get_running_loop().create_task(self._expire(self.spare))

    async def _expire(self, spare):
        try:
            await asyncio.sleep(self.warm_seconds)
        except asyncio.CancelledError:
            return
        if self.spare is spare:
            self.spare, self._expiry = None, None
            self.counts["spares_expired"] += 1
            await self._kill(spare)

    async def close(self):
        """Stop the waiting child; for the service's shutdown."""
        spare = await self._take_spare()
        if spare is not None:
            await self._kill(spare)

    # ----------------------------------------------------------------- jobs

    async def execute(self, request: Request, options=None):
        if self.busy:
            self.counts["rejected"] += 1
            raise HTTPException(429, "worker_busy")
        self.busy = True
        self.started = time.monotonic()
        process = None
        reader = None
        try:
            with tempfile.NamedTemporaryFile(suffix=self.suffix) as source:
                async def receive_source():
                    size = 0
                    async for chunk in request.stream():
                        size += len(chunk)
                        if size > self.max_bytes:
                            raise HTTPException(413, "worker_input_limit")
                        source.write(chunk)
                await asyncio.wait_for(receive_source(), timeout=self.timeout)
                source.flush()
                if self.prewarm:
                    process = await self._take_spare()
                    self.counts["warm_starts" if process else "cold_starts"] += 1
                if process is None:
                    process = await self._spawn(source.name, options)
                self.pid = process.pid

                async def collect():
                    if self.prewarm:
                        # A child that dies while loading closes stdout before READY.
                        if await process.stdout.readline() != READY:
                            await process.wait()
                            raise HTTPException(422, "worker_conversion_failed")
                        job = json.dumps({"source": source.name, "options": options or {}})
                        process.stdin.write(job.encode() + b"\n")
                        await process.stdin.drain()
                        process.stdin.close()
                    chunks, size = [], 0
                    while True:
                        chunk = await process.stdout.read(65536)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > 20_000_000:
                            raise HTTPException(413, "worker_output_limit")
                        chunks.append(chunk)
                    await process.wait()
                    if process.returncode:
                        raise HTTPException(422, "worker_conversion_failed")
                    try:
                        return json.loads(b"".join(chunks))
                    except ValueError:
                        raise HTTPException(422, "worker_invalid_output") from None

                reader = asyncio.create_task(collect())
                while not reader.done():
                    if await request.is_disconnected():
                        self.counts["cancelled"] += 1
                        raise HTTPException(499, "worker_client_disconnected")
                    if time.monotonic() - self.started > self.timeout:
                        self.counts["timed_out"] += 1
                        raise HTTPException(504, "worker_deadline_exceeded")
                    await asyncio.wait({reader}, timeout=0.05)
                result = await reader
                self.counts["completed"] += 1
                return result
        except asyncio.TimeoutError:
            self.counts["timed_out"] += 1
            self.counts["failed"] += 1
            raise HTTPException(504, "worker_deadline_exceeded") from None
        except asyncio.CancelledError:
            self.counts["cancelled"] += 1
            raise
        except (HTTPException, BrokenPipeError, ConnectionResetError) as exc:
            self.counts["failed"] += 1
            if isinstance(exc, HTTPException):
                raise
            # The child died between READY and reading its job.
            raise HTTPException(422, "worker_conversion_failed") from None
        finally:
            if process is not None:
                await self._kill(process)
            if reader is not None:
                if not reader.done():
                    reader.cancel()
                await asyncio.gather(reader, return_exceptions=True)
            self.pid = None
            # Start the next child only once this one is gone, so a job never
            # shares the CPU or memory with the next child's model loading.
            await asyncio.shield(self._start_spare())
            self.busy = False
            self.started = None
