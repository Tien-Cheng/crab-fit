#!/usr/bin/env python3
"""Small deterministic Crab Fit API fixture used by skill evaluations."""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

EVENT_ID = "team-sync-123456"
TIMES = [
    "0100-30072026",
    "0130-30072026",
    "0200-30072026",
    "0230-30072026",
]


class Handler(BaseHTTPRequestHandler):
    def _json(self, status: int, body: object) -> None:
        encoded = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:  # noqa: N802
        if self.path == f"/event/{EVENT_ID}":
            self._json(
                200,
                {
                    "id": EVENT_ID,
                    "name": "Team sync",
                    "times": TIMES,
                    "timezone": "Asia/Singapore",
                    "created_at": 1784793600,
                },
            )
            return
        if self.path == f"/event/{EVENT_ID}/people":
            self._json(
                200,
                [
                    {"name": "Aisha", "availability": TIMES, "created_at": 1784793601},
                    {"name": "Ben", "availability": TIMES[:2], "created_at": 1784793602},
                    {"name": "Chen", "availability": TIMES[1:], "created_at": 1784793603},
                ],
            )
            return
        self._json(404, {"error": "not found"})

    def log_message(self, format: str, *args: object) -> None:
        return


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
