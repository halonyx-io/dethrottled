#!/usr/bin/env python3
"""A stand-in dethrottled API whose /research and /fetch return ten rows of a fixed
total size, the tenth marked MARKER9, so a client can be asked whether it saw them.

  python3 backend.py PORT TOTAL_CHARS
"""
import json
import random
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

WORDS = "the of model vector database licence apache open source stars github page read".split()


def text(size: int, rng: random.Random) -> str:
    out, length = [], 0
    while length < size:
        word = rng.choice(WORDS)
        out.append(word)
        length += len(word) + 1
    return " ".join(out)[:size]


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, body):
        data = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.reply({"status": "ok", "version": "stand-in"})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("content-length", 0)))
        rng = random.Random(1)
        per = TOTAL // 10
        rows = [{"url": f"https://example.org/{i}", "quality": "ok",
                 "content": f"MARKER{i} " + text(per - 40, rng)} for i in range(10)]
        if self.path == "/research":
            self.reply({"sources": rows, "queries": [], "question": "q", "summary": {},
                        "coverage": {}})
        else:
            self.reply(rows)


if __name__ == "__main__":
    TOTAL = int(sys.argv[2])
    ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
