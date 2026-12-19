"""Lab-only ONNX Runtime options for evaluations/efficiency (never shipped).

Mounted on PYTHONPATH inside a throwaway measurement container, so one image can
be measured with and without session options before any product code changes:

  EFF_ONNX_SPIN=0        intra/inter-op thread pools do not spin-wait
  EFF_ONNX_ARENA=shrink  no memory pattern; the CPU arena shrinks after each run
  EFF_MALLOC_TRIM=N      every N seconds, glibc malloc_trim(0) returns free heap
                         pages to the system (a candidate for idle memory)
"""
import os

_TRIM = os.environ.get("EFF_MALLOC_TRIM", "")
if _TRIM:
    import ctypes
    import threading
    import time

    def _trim_forever(every=float(_TRIM)):
        libc = ctypes.CDLL("libc.so.6")
        while True:
            time.sleep(every)
            libc.malloc_trim(0)

    threading.Thread(target=_trim_forever, name="eff-malloc-trim", daemon=True).start()

_SPIN = os.environ.get("EFF_ONNX_SPIN", "")
_ARENA = os.environ.get("EFF_ONNX_ARENA", "")

if _SPIN == "0" or _ARENA == "shrink":
    import onnxruntime as _ort

    _Base = _ort.InferenceSession

    class _LabSession(_Base):
        def __init__(self, path_or_bytes, sess_options=None, *args, **kwargs):
            options = sess_options or _ort.SessionOptions()
            if _SPIN == "0":
                options.add_session_config_entry("session.intra_op.allow_spinning", "0")
                options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            if _ARENA == "shrink":
                options.enable_mem_pattern = False
            super().__init__(path_or_bytes, options, *args, **kwargs)

        def run(self, output_names, input_feed, run_options=None):
            if _ARENA == "shrink":
                run_options = run_options or _ort.RunOptions()
                run_options.add_run_config_entry(
                    "memory.enable_memory_arena_shrinkage", "cpu:0")
            return super().run(output_names, input_feed, run_options)

    _ort.InferenceSession = _LabSession
