"""Measure the mcp 2.4.1 input bounds instead of trusting the changelog.

Run with the SDK installed:

    pip install "mcp==2.4.1"
    python probe_sdk.py

Measured on 2026-12-29 with mcp 2.4.1, pydantic 2.14.4,
pydantic-core 2.50.5, Python 3.12: pydantic_core.from_json accepts
nesting depth 200 and rejects 201; json.loads accepts depth 1,000;
ElicitResult accepts a 1,000-item multi-select list and rejects 1,001.
"""

from __future__ import annotations

import json


def nesting(depth: int) -> bytes:
    return b"[" * depth + b"1" + b"]" * depth


def main() -> None:
    import pydantic_core
    from mcp_types import ElicitResult

    print("depth  json.loads  pydantic_core.from_json")
    for depth in (32, 200, 201, 1_000):
        try:
            json.loads(nesting(depth))
            stdlib = "ok"
        except RecursionError:
            stdlib = "RecursionError"
        try:
            pydantic_core.from_json(nesting(depth))
            bounded = "ok"
        except ValueError as exc:
            bounded = f"ValueError: {exc}"
        print(f"{depth:>5}  {stdlib:<11} {bounded}")

    for count in (999, 1_000, 1_001):
        try:
            ElicitResult(action="accept", content={"tags": ["a"] * count})
            print(f"ElicitResult tags={count}: ok")
        except Exception as exc:  # pydantic ValidationError
            print(f"ElicitResult tags={count}: {type(exc).__name__}")


if __name__ == "__main__":
    main()
