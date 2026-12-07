"""Resolve the tricky place names against the live services and record the outcome.

Writes ``place-resolution-<date>.json`` (what each name resolved to) and, with
``--fixtures``, the raw responses the offline tests replay.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from waterwatch.places import PlaceResolver

TRICKY_NAMES = [
    "Lake Mead, Nevada",
    "Lake Powell, Utah",
    "Lake Tahoe",
    "Lake Mead, Florida",
    "Springfield",
    "Las Vegas, Nevada",
    "Clark County, Nevada",
    "Chesapeake Bay, Maryland",
]


# Names whose raw responses are kept for the offline tests (they come first above).
FIXTURE_NAMES = TRICKY_NAMES[:7]


class Recorder(httpx.HTTPTransport):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[dict] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        body = request.read().decode()
        response = super().handle_request(request)
        response.read()
        self.calls.append(
            {
                "method": request.method,
                "url": str(request.url),
                "body": body,
                "status": response.status_code,
                "text": response.text,
            }
        )
        return response


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path)
    args = parser.parse_args()
    recorder = Recorder()
    client = httpx.Client(transport=recorder, timeout=120.0)
    resolver = PlaceResolver(client=client)
    started = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    results = []
    fixture_calls = 0
    for name in TRICKY_NAMES:
        results.append(resolver.resolve(name))
        if name in FIXTURE_NAMES:
            fixture_calls = len(recorder.calls)
    client.close()
    args.output.write_text(
        json.dumps({"recorded_at": started, "results": results}, indent=2) + "\n"
    )
    if args.fixtures:
        args.fixtures.write_text(json.dumps(recorder.calls[:fixture_calls], separators=(",", ":")) + "\n")
    for r in results:
        detail = r["name"] if r["status"] == "resolved" else r["reason"]
        counties = ", ".join(f"{c['name']} {c['state']} ({c['fips']})" for c in r["counties"])
        print(f"{r['query']!r}: {r['status']} [{r['kind']}] {detail} | {counties}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
