"""Input bounds for an MCP server, checked before expensive work runs.

Targets mcp 2.4.1 (2026-12-21) on Python 3.12. The SDK bounds JSON
nesting at decode time, ElicitResult multi-select lists at 1,000 items,
and formatted log messages at 4,096 characters. It does not bound your
request body size, your tool arguments, or your tool results. Those
budgets are yours, and this module is a small, dependency-free way to
enforce them at the boundary, before parsing or validation allocates
anything proportional to the attacker's input.

Every check returns a list of Finding objects instead of raising, so a
handler can log the bound that fired and return one protocol error.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

# SDK floors in mcp 2.4.1. Your own limits should usually be tighter.
SDK_ELICIT_LIST_MAX = 1000
SDK_LOG_MESSAGE_MAX = 4096

# Starting budgets for a typical tool server. Tune per tool: a search
# tool and a file-upload tool do not share a body budget.
DEFAULT_MAX_BODY_BYTES = 1_048_576  # 1 MiB
DEFAULT_MAX_JSON_DEPTH = 32
DEFAULT_MAX_ARGUMENT_KEYS = 64
DEFAULT_MAX_STRING_CHARS = 32_768
DEFAULT_MAX_LIST_ITEMS = 256
DEFAULT_MAX_RESULT_BYTES = 262_144  # 256 KiB


@dataclass(frozen=True)
class Finding:
    bound: str
    detail: str


def json_depth(body: bytes) -> int:
    """Maximum container nesting in a JSON document, scanned in one pass.

    Strings and escapes are honoured, so brackets inside a string value
    do not count. The scan never builds the parsed value, which is the
    point: depth is known before any recursive parser runs.
    """
    depth = 0
    deepest = 0
    in_string = False
    escaped = False
    for byte in body:
        char = chr(byte)
        if in_string:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif char in "]}":
            depth = max(0, depth - 1)
    return deepest


def check_body(
    body: bytes,
    max_bytes: int = DEFAULT_MAX_BODY_BYTES,
    max_depth: int = DEFAULT_MAX_JSON_DEPTH,
) -> list[Finding]:
    """Bound a raw request body before it is decoded."""
    findings: list[Finding] = []
    if len(body) > max_bytes:
        findings.append(
            Finding("body_bytes", f"{len(body)} bytes exceeds {max_bytes}")
        )
        # Depth-scanning an oversized body is still linear and cheap,
        # but the size finding already decides the request.
        return findings
    depth = json_depth(body)
    if depth > max_depth:
        findings.append(
            Finding("json_depth", f"nesting depth {depth} exceeds {max_depth}")
        )
    return findings


def _walk(value: object, depth: int, path: str, limits: dict, out: list) -> None:
    if depth > limits["max_depth"]:
        out.append(Finding("argument_depth", f"{path} nested past {limits['max_depth']}"))
        return
    if isinstance(value, dict):
        if len(value) > limits["max_keys"]:
            out.append(
                Finding("argument_keys", f"{path} has {len(value)} keys, "
                        f"limit {limits['max_keys']}")
            )
        for key, item in value.items():
            if not isinstance(key, str):
                out.append(Finding("argument_key_type", f"{path} key {key!r} is not a string"))
                continue
            if len(key) > limits["max_string"]:
                out.append(Finding("argument_key_length", f"{path} key exceeds limit"))
            _walk(item, depth + 1, f"{path}.{key}", limits, out)
    elif isinstance(value, list):
        if len(value) > limits["max_list"]:
            out.append(
                Finding("argument_list", f"{path} has {len(value)} items, "
                        f"limit {limits['max_list']}")
            )
        for index, item in enumerate(value[: limits["max_list"]]):
            _walk(item, depth + 1, f"{path}[{index}]", limits, out)
    elif isinstance(value, str):
        if len(value) > limits["max_string"]:
            out.append(
                Finding("argument_string", f"{path} is {len(value)} chars, "
                        f"limit {limits['max_string']}")
            )


def check_arguments(
    arguments: dict,
    max_keys: int = DEFAULT_MAX_ARGUMENT_KEYS,
    max_string: int = DEFAULT_MAX_STRING_CHARS,
    max_list: int = DEFAULT_MAX_LIST_ITEMS,
    max_depth: int = DEFAULT_MAX_JSON_DEPTH,
) -> list[Finding]:
    """Bound decoded tool arguments before the handler sees them."""
    if not isinstance(arguments, dict):
        return [Finding("argument_type", "tool arguments must be an object")]
    findings: list[Finding] = []
    limits = {
        "max_keys": max_keys,
        "max_string": max_string,
        "max_list": max_list,
        "max_depth": max_depth,
    }
    _walk(arguments, 1, "arguments", limits, findings)
    return findings


def check_elicitation(
    content: dict | None,
    max_list: int = SDK_ELICIT_LIST_MAX,
    max_string: int = DEFAULT_MAX_STRING_CHARS,
) -> list[Finding]:
    """Bound an elicitation answer at least as tightly as the SDK does.

    mcp 2.4.1 rejects a multi-select list over 1,000 items during wire
    validation. A form that offers 12 choices should set max_list=12:
    the SDK bound stops resource exhaustion, your bound stops nonsense.
    """
    if content is None:
        return []
    findings: list[Finding] = []
    for field, value in content.items():
        if isinstance(value, list):
            if len(value) > max_list:
                findings.append(
                    Finding("elicit_list", f"{field} has {len(value)} items, "
                            f"limit {max_list}")
                )
            for item in value:
                if isinstance(item, str) and len(item) > max_string:
                    findings.append(
                        Finding("elicit_string", f"{field} item exceeds {max_string} chars")
                    )
                    break
        elif isinstance(value, str) and len(value) > max_string:
            findings.append(
                Finding("elicit_string", f"{field} is {len(value)} chars, "
                        f"limit {max_string}")
            )
    return findings


def check_result_size(
    result: object, max_bytes: int = DEFAULT_MAX_RESULT_BYTES
) -> list[Finding]:
    """Bound what a tool returns, so one call cannot flood the client.

    The result is serialized once to measure it. If serialization is
    itself the expensive step, bound the inputs to it (rows, bytes read)
    before building the result.
    """
    try:
        encoded = json.dumps(result, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        return [Finding("result_serializable", f"result is not JSON: {exc}")]
    if len(encoded) > max_bytes:
        return [Finding("result_bytes", f"{len(encoded)} bytes exceeds {max_bytes}")]
    return []


_REDACT_KEYS = {"password", "token", "secret", "api_key", "authorization"}


def safe_log_value(value: object, max_chars: int = SDK_LOG_MESSAGE_MAX) -> str:
    """Render a value for a log line: redacted first, truncated second.

    Truncation alone is not redaction: a secret in the first 4,096
    characters still lands in the log. Keys that name credentials are
    replaced before rendering, then the whole string is capped with a
    marker that says how much was dropped.
    """

    def redact(item: object) -> object:
        if isinstance(item, dict):
            return {
                key: "[redacted]" if key.lower() in _REDACT_KEYS else redact(val)
                for key, val in item.items()
            }
        if isinstance(item, list):
            return [redact(val) for val in item]
        return item

    try:
        rendered = json.dumps(redact(value), ensure_ascii=False, default=str)
    except RecursionError:
        rendered = "[value nested too deep to log]"
    if len(rendered) <= max_chars:
        return rendered
    dropped = len(rendered) - max_chars
    return rendered[:max_chars] + f"...[truncated {dropped} chars]"
