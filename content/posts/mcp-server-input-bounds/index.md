---
title: "Bounding MCP Server Inputs Before They Cost You"
description: >-
  mcp 2.4.1 bounds JSON nesting, elicitation lists and log lines. The body, argument and result budgets are still yours to set, before expensive work runs.
date: 2026-12-29 15:00:00 +0000
author: ritesh
categories: [AI, Security]
tags: [mcp, python, input-validation, denial-of-service, elicitation, logging]
kind: Deep Dive
draft: false
cover:
  image: cover.webp
  alt: "Cover: three input bounds, nesting depth 201 rejected at decode, 1,001 elicitation items rejected at validation, and a 4,096 character log message cap."
---

This article targets **mcp 2.4.1** (the MCP Python SDK, released 2026-12-21), **pydantic 2.14.4** with **pydantic-core 2.50.5**, **Python 3.12**, and the **MCP specification 2026-07-28** transport. The shipped code is [bounds.py](bounds.py), a dependency-free checker for the budgets the SDK does not set, [probe_sdk.py](probe_sdk.py), which measures the bounds the SDK does set, [demo.py](demo.py), and [test_bounds.py](test_bounds.py), 32 tests, all passing with mcp 2.4.1 installed.

An MCP server takes input from two untrusted directions at once. The client is software you may not control, and the tool arguments are chosen by a model reading prompts and retrieved documents you also do not control. [Stateless MCP servers](/posts/mcp-stateless-servers/) made routing easier; they did not make the payloads trustworthy. Every field that arrives is a size, a depth, and a count that somebody else picked, and each one is paid for in your process before your handler runs: in the JSON decoder, in model validation, in the log formatter.

mcp 2.4.1, released 2026-12-21, is a small release with a clear theme. Its notes say it "tightens request parsing and logging bounds on the 2.x line", and the three runtime changes each close a place where an oversized input could make the server do unbounded work. This article measures those three bounds, then covers the budgets that remain yours, because the SDK bounds are floors, not a complete input policy.

> [!NOTE]
> **In short**
> - Upgrade to mcp 2.4.1. Streamable HTTP bodies are now decoded with `pydantic_core.from_json()`, elicitation multi-select lists are capped at 1,000 items, and formatted log messages are capped at 4,096 characters.
> - Measured here: `pydantic_core.from_json` accepts nesting depth 200 and rejects 201, while stdlib `json.loads` still parses depth 1,000. Reject at your own depth (32 is plenty for tool arguments), not at the parser limit.
> - The SDK sets no body-size, tool-argument, or result-size budget. Set all three per tool, and check them before parsing, validating, or querying anything.
> - A form that offers 12 choices should reject a 13-item answer. The 1,000-item SDK cap stops resource exhaustion; your cap stops nonsense.
> - Truncation is not redaction. A secret inside the first 4,096 characters still lands in the log, so redact credential-shaped keys first and truncate second.

## What changed in 2.4.1

The previous release, 2.4.0 (2026-12-18), added the OAuth client, provisional Agent Skills, and extension points. 2.4.1 changes no API. It changes what the server is willing to spend on a hostile or broken client, in three places.

**Decode.** Bodies on the 2026-07-28 Streamable HTTP transport are now decoded with `pydantic_core.from_json()` instead of `json.loads()`, matching the legacy transport. The release notes give the reason: "rejecting overly nested JSON before Pydantic model validation runs", while preserving request-id recovery on a parse error. The failure this closes is a mismatch between two recursion limits. `json.loads` happily builds a structure nested far deeper than Pydantic validation can walk, so the expensive part, unwinding through validation errors, happened after the cheap part had already succeeded.

**Wire validation.** `ElicitResult.content` multi-select `list[str]` values are bounded to 1,000 items at the wire input layer, via `Annotated[list[str], Field(max_length=1000)]`. Elicitation is how a server asks the user for structured input mid-call; form mode schemas are flat objects with primitive properties, and the only array shape is a multi-select enum. Before this bound, a client could return a list of any length and the server would allocate and validate every element before user code saw it.

**Logging.** `configure_logging()` now passes `keywords=[]` to Rich's `RichHandler` and formats messages with `%(message).4096s`, "so oversized log lines cannot stall the event loop". Keyword highlighting scans the message for patterns; on a megabyte-long line that scan is the stall. The format cap truncates the formatted message at 4,096 characters.

None of the three is assigned a CVE in the release notes, and none should be read as a security audit of the SDK. They are resource bounds, and the right response is to upgrade and then finish the job at your own layer.

![Four layers of an MCP request, wire decode, wire validation, tool handler and logging, each with its bound and whether the SDK or the server author owns it.](bounds-layers.svg "Three bounds ship with the SDK. The handler layer has no default until you set one."){: .figure}

## Measuring the decode bound

Changelog claims about parser limits are easy to repeat and easy to get wrong, so [probe_sdk.py](probe_sdk.py) measures them against the installed SDK:

```console
$ python probe_sdk.py
depth  json.loads  pydantic_core.from_json
   32  ok          ok
  200  ok          ok
  201  ok          ValueError: recursion limit exceeded at line 1 column 202
 1000  ok          ValueError: recursion limit exceeded at line 1 column 202
ElicitResult tags=999: ok
ElicitResult tags=1000: ok
ElicitResult tags=1001: ValidationError
```

Two things follow. First, the exact threshold, depth 200 accepted and 201 rejected on pydantic-core 2.50.5, is an implementation detail of the decoder, not a protocol guarantee. Do not write code that depends on 200; write code that depends on your own, much smaller budget. Second, the gap between the two decoders is the vulnerability shape in miniature: any pipeline where an early stage accepts more than a later stage can process will spend its resources in the later stage, on input the early stage should have refused. The same shape appeared in [OAuth discovery issuer validation](/posts/oauth-discovery-issuer-validation/), where a check existed on one path and not on the fallback path.

Real tool arguments are shallow. A query string, a limit, a filter object: depth 32 covers every legitimate shape I can construct, with room to spare. So check depth yourself, on the raw bytes, before decoding. [bounds.py](bounds.py) scans the body in one pass, honouring strings and escapes so brackets inside a string value do not count, and never builds the parsed value:

```python
findings = check_body(body)          # 1 MiB and depth 32 by default
if findings:
    return protocol_error(findings[0].bound)
```

The size check runs first and returns immediately. Depth-scanning a two-megabyte body is linear and cheap, but there is no reason to spend even that on a request that has already failed its budget.

![Measured nesting limits: pydantic_core.from_json accepts depth 200 and rejects 201, json.loads still parses depth 1,000, and the recommended server budget is depth 32.](nesting-depth.svg "The parser limit is a floor. Your budget should be far below it."){: .figure}

## The budgets the SDK does not set

The MCP specification's tool security considerations are blunt: servers must validate all tool inputs, implement access controls, rate limit tool invocations, and sanitize tool outputs. Validation against the tool's `inputSchema` checks shape, not size. A string argument with no `maxLength` in the schema is unbounded, and so is an array with no `maxItems`. Three budgets cover most of the exposure.

**Body bytes.** Nothing in 2.4.1 caps the request body. Put the cap at the edge you control: the reverse proxy's body limit if you have one, and `check_body` in the handler path if you do not. Size it per deployment, not per hope: a search tool needs kilobytes, a document-ingestion tool may need megabytes, and neither needs unbounded.

**Argument shape.** After decoding, bound the decoded arguments before the handler runs: key count, string length, list length, nesting depth. [bounds.py](bounds.py) defaults to 64 keys, 32,768 characters per string, 256 list items, and depth 32, and walks nested objects so a long string cannot hide inside a filter:

```python
findings = check_arguments(arguments)
if findings:
    return tool_error(findings[0].detail)
```

These defaults are starting points, not recommendations carved in stone. The discipline that matters is that every tool has numbers, the numbers are in code where a reviewer can see them, and a test proves each bound fires. Where the JSON Schema can express the same limit (`maxLength`, `maxItems`, `maxProperties`), put it there too, so clients see the constraint before they call. The schema is documentation for honest clients; the runtime check is enforcement against the rest.

**Result size.** Bounds run in both directions. A tool that returns an unbounded result floods the client, the model's context window, and your own log pipeline in one call. `check_result_size` serializes the result once and rejects it over budget (256 KiB by default). If serialization is itself the expensive step, bound the inputs to it instead: rows fetched, bytes read from disk, pages followed. The cheapest place to stop a megabyte result is the query that produces it, with a `LIMIT` the caller cannot raise past your ceiling.

Timeouts belong in the same list. A bound on size without a bound on time still lets one call hold a worker while a downstream dependency hangs. Set a per-tool deadline, propagate it to every network and database call the handler makes, and return a tool error when it fires rather than letting the client discover it.

## Elicitation: the cap is a floor

The 1,000-item elicitation cap is the clearest example of a floor that should not become your policy. Your form knows how many choices it offered. If it offered 12 environments, an answer with 13 items is not a large answer, it is a wrong one, and it should be rejected as wrong:

```python
findings = check_elicitation(result.content, max_list=12)
```

The same applies to string fields. The SDK bounds the list length; it does not bound the length of each string in it, or of a plain string answer. `check_elicitation` applies a per-string cap as well. And the specification's rule still stands above all of this: form mode elicitation must never request sensitive information such as passwords or API keys. That is what URL mode is for, where the secret never passes through the MCP client. A size bound does not make a secret safe to collect in-band.

![An elicitation answer with 1,000 multi-select items is accepted at wire validation and reaches the handler, while 1,001 items fail validation and the handler never runs.](elicitation-cap.svg "Over the cap, rejection happens before your code allocates anything per item."){: .figure}

## Logging: truncate after redacting

The 4,096-character log cap protects the event loop. It does not protect the log's readers, or the people whose data is in it. Tool arguments routinely contain queries, document text, and occasionally credentials a model was handed. Logging them raw is how a debugging convenience becomes a data leak with a retention policy, the same failure as recording prompt contents by default in [LLM traces](/posts/tracing-llm-calls-otel-genai/).

So render log values through a function that redacts first and truncates second. `safe_log_value` replaces values under credential-shaped keys (`password`, `token`, `secret`, `api_key`, `authorization`) before rendering, then caps the rendered string and says how much was dropped:

```python
logger.info("tool call %s", safe_log_value(arguments))
```

A truncated log line with a marker is honest about what it dropped. A silently truncated one invites the next engineer to debug from a prefix and conclude the suffix never existed.

## Failure modes

| What you see | Cause | Fix |
| :--- | :--- | :--- |
| Worker stalls on one request, CPU pinned in validation | Body nested deeper than validation can walk; decoded with `json.loads` on an old SDK or your own endpoint | Upgrade to mcp 2.4.1; check depth on raw bytes against your own budget before decoding |
| Memory grows with client count, no single huge request | No body or argument budget; many medium requests each allocate freely | Per-tool body, argument and result budgets; rate limit invocations as the specification requires |
| Elicitation answer accepted with values never offered | Treating the 1,000-item SDK cap as validation of the answer | Check the answer against the form you sent: item count, allowed values, string lengths |
| Log pipeline bill spikes, or a secret turns up in logs | Raw arguments logged at full length; truncation trusted as redaction | Redact credential-shaped keys, then truncate with a dropped-count marker; log sizes and bound names, not payloads |
| Legitimate client starts failing after the upgrade | It was sending nesting or lists past the new bounds, or your new budgets are tighter than its real shapes | Log which bound fired, with the measured size; raise the specific budget for that tool, not all of them |

The last row is the operational argument for findings over exceptions. When a bound fires in production, the question is never just "reject or accept", it is "which bound, at what measured size, from which client". A checker that returns the bound name and the measured value makes that a log line instead of an investigation.

## Proving it works

[test_bounds.py](test_bounds.py) covers both halves: the checker and the measured SDK behaviour. The SDK tests assert depth 200 parses and 201 raises, that stdlib `json.loads` accepts depth 1,000, and that `ElicitResult` accepts 1,000 items and rejects 1,001. They skip cleanly when mcp is not installed, so the stdlib checker tests still run anywhere. The checker tests include the cases a naive depth scan gets wrong: brackets inside string values, an escaped quote keeping a string open, and an escaped backslash before a closing quote.

```console
$ python -m unittest test_bounds
Ran 32 tests in 0.012s

OK
```

Run the probe after every SDK upgrade. If a future release moves the decode threshold or the elicitation cap, the probe shows it in one command, and the article's numbers become a dated measurement instead of a stale claim.

## Operating it

Emit one counter per bound, labelled by tool name and bound name: `mcp_input_bound_rejected_total{tool, bound}`. Alert on a sustained rate from a single client, which is either an attack or a broken integration, and dashboard the measured sizes near each budget so you can see a legitimate client approaching a limit before it hits it. Keep the payload out of the log line; the bound name, the measured size, and the tool name are enough to act on.

## Trade-offs

Tight bounds break unusual legitimate clients, and loose bounds are decoration. The way out is per-tool budgets derived from what the tool actually accepts, reviewed like any other interface contract, with the rejection counter telling you when reality disagrees. The alternative, relying on schema validation alone, checks that input is the right shape while leaving its size to the sender. The other alternative, bounding only at the proxy, misses everything the proxy cannot see: decoded argument shapes, elicitation answers, result sizes, and log lines. Defence in depth is not a slogan here; each layer sees a different representation of the same input, and each bound belongs at the earliest layer that can measure it.

## Checklist

- [ ] mcp 2.4.1 or later, pinned, with the probe re-run on upgrade
- [ ] Body-size cap at the proxy and in the handler path, sized per tool
- [ ] JSON depth checked on raw bytes, well below the parser limit
- [ ] Argument budgets (keys, string length, list length, depth) enforced before the handler, mirrored in the tool schema where expressible
- [ ] Elicitation answers checked against the form sent, not just the SDK cap; no secrets collected in form mode
- [ ] Result-size budget and per-tool timeout, with downstream calls bounded by both
- [ ] Log values redacted before truncation; bound rejections counted by tool and bound name

## References

- [mcp v2.4.1 release notes: Bounded JSON decoding, elicitation lists, and Rich logging](https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.4.1), *modelcontextprotocol/python-sdk*, 2026-12-21
- [mcp v2.4.0 release notes](https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.4.0), *modelcontextprotocol/python-sdk*, 2026-12-18
- [Elicitation](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation), *Model Context Protocol specification*
- [Tools: security considerations](https://modelcontextprotocol.io/specification/2025-06-18/server/tools), *Model Context Protocol specification*
- [Elicitation: ask the user for input](https://py.sdk.modelcontextprotocol.io/handlers/elicitation/), *MCP Python SDK documentation*
