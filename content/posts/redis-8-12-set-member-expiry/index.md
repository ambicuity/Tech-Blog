---
title: "Redis 8.12 Set-Member Expiry: Per-Item TTLs in One Set"
description: >-
  Redis 8.12 lets each member of a set carry its own TTL, so one set can hold
  live sessions, a dedup window, or short-lived tags. Measured on 8.12.2:
  semantics, memory, and the three mistakes.
date: 2026-12-01 15:30:00 +0000
updated: 2026-12-08 15:10:00 +0000
author: ritesh
categories: [Database, Performance]
tags: [redis, sets, ttl, expiration, caching, sessions, python]
kind: Deep Dive
draft: false
cover:
  image: cover.webp
  alt: Two bars comparing 1000 session keys against a single set holding 1000 sessions with per-member TTLs.
---

A Redis set has always been all or nothing on lifetime. You could expire the whole key with `EXPIRE`, or keep it forever. When the members had different lifetimes, a session list, a dedup window, a set of short-lived tags, you had two workarounds, and both were ugly.

The first workaround is one key per item: `session:alice` with `EX 3600`, `session:bob` with `EX 60`, and so on. It works, but a thousand sessions become a thousand keys, and every question about the whole group, how many sessions are live, which ones, becomes a `SCAN` plus a thousand `GET`s, or a second index you maintain by hand.

The second workaround is a sorted set with the deadline as the score, plus a background job that runs `ZREMRANGEBYSCORE` on a schedule. It works too, but the expiry is only as prompt as the job interval, the job is a new failure mode, and the membership check costs two round trips: one to read the score, one to decide whether the member is still live.

Redis 8.12, released 2026-11-22, removes the workaround. Each member of a set can now carry its own TTL, set with `SEXPIRE` and friends, read back with `STTL`, cleared with `SPERSIST`, or attached at insert time with `SADDEX`. This article targets **Redis 8.12.2 and Python 3.12**. Every number below was measured on a Redis 8.12.2 server built from the release source in this run, with the probe harness shipped next to the article (`sexpire_probe.py`, standard library only). Run 8.12.2, not 8.10: the commands do not exist before 8.12. This article was updated on 2026-12-08: Redis 8.12.2, released 2026-12-08, is a SECURITY release that fixes a Sentinel config-injection flaw that could lead to remote code execution, a Lua debugger ACL bypass, commands running as the default user after their user was deleted or its authentication was revoked, and a Vector Sets crash; 8.12.1, released 2026-12-04, fixes a TLS handshake hang above 1024 connections. SEXPIRE behavior is unchanged in both releases, so every measurement below still holds.

> [!NOTE]
> **In short**
> - `SEXPIRE key seconds MEMBERS n member...` gives each named member its own TTL. The member is removed when it expires; its siblings are untouched.
> - `SADD` on an existing member leaves that member's TTL untouched. To refresh a member, call `SEXPIRE` again; re-adding it does nothing.
> - `SCARD` can count members that have expired but have not been reclaimed yet. `SMEMBERS` never shows them. Do not build a capacity check on `SCARD`.
> - Member expiry emits a `sexpired` keyspace event that names the key, not the member. If you need to know *which* member expired, re-read the set.
> - Enabling expiry on a set converts its encoding, and the conversion does not reverse: a 200-integer `intset` went from 428 bytes to 6,232 bytes, and stayed a `hashtable` after `SPERSIST`.

## How member expiry works

A set member with a TTL is the same idea as a key with a TTL, moved one level down. The set keeps one expiration timestamp per member, in a side table the member's encoding did not have before. That is the whole mechanism, and the two consequences that matter both follow from it.

The first consequence is reclamation. An expired member is gone logically the moment its TTL passes: every set command except `SCARD` treats it as missing, even before Redis removes the bytes. Physical removal happens the same two ways key expiry does, lazily when the member is touched, and incrementally by the active expiry cycle in the background. The `expired` keyspace event never fires for a member, because no key expired; a `sexpired` event fires for the key instead, which the mistakes section returns to.

The second consequence is encoding. A set that never had a member TTL stores members as compactly as possible: an `intset` for small sets of integers, a `listpack` for small sets of short strings. The moment any member gets a TTL, the set needs a place to store expirations, so it converts: `listpack` becomes `listpackex`, and an `intset` jumps straight to a `hashtable`, because there is no expiring intset encoding. The conversion is one way. `SPERSIST` removes the TTL but leaves the encoding where it is.

![One set holds three session members with different lifetimes. The member with a 2 second TTL is gone 3 seconds later; the member with a 60 second TTL and the persistent member are still there.](member-expiry.svg "One set, three lifetimes: the 2 second member expires while its siblings survive."){: .figure}

This is the same design Redis already shipped for hash fields: `HEXPIRE` has set per-field TTLs since 7.4.0, with the same return codes (`1` set, `0` condition not met, `-2` no such field, `2` removed by a zero TTL) and the same `NX`, `XX`, `GT`, and `LT` conditions. If you know `HEXPIRE`, `SEXPIRE` is the set-shaped copy, with one difference in the write path: `HSET` replaces a field and clears its TTL, while `SADD` leaves a member's TTL untouched. The one asymmetry worth knowing is that sorted-set commands taking sets as input, such as `ZUNION`, return an error when an input set has member expirations, so a set that gains TTLs can no longer feed a `ZUNION`.

## The commands

Ten commands make up the family. The shape to learn is `SEXPIRE` itself; the rest are the same verb in seconds, milliseconds, or absolute time.

| Command | What it does |
| :--- | :--- |
| `SEXPIRE key seconds [NX\|XX\|GT\|LT] MEMBERS n m...` | Set a TTL in seconds on named members |
| `SPEXPIRE`, `SEXPIREAT`, `SPEXPIREAT` | Same, in milliseconds, or as an absolute Unix time |
| `STTL`, `SPTTL` | Remaining TTL per member; `-1` means persistent, `-2` means no such member |
| `SEXPIRETIME`, `SPEXPIRETIME` | Absolute expiration timestamp per member; `-1` means persistent |
| `SPERSIST key MEMBERS n m...` | Remove the TTL; the member becomes persistent again |
| `SADDEX key [MNX\|MXX] [EX\|PX\|EXAT\|PXAT\|KEEPTTL] MEMBERS n m...` | Add members and set their TTL in the same command |

The return codes are per member, in the order you named them. `1` means the expiration was set or updated, `0` means the `NX`, `XX`, `GT`, or `LT` condition was not met, `-2` means no such member, and `2` means the member was removed because you passed a zero TTL or a past timestamp. `SPERSIST` returns `1` when it removed a TTL, `-1` when the member had none, and `-2` for a missing member.

The probe runs the whole family against the real server. This is the core of it, a session set with three lifetimes:

```python
client.execute("SADD", "sessions", "sess:alice", "sess:bob", "sess:carol")
client.execute("SEXPIRE", "sessions", 2, "MEMBERS", 1, "sess:alice")
client.execute("SEXPIRE", "sessions", 60, "MEMBERS", 1, "sess:bob")
client.execute("STTL", "sessions", "MEMBERS", 3,
               "sess:alice", "sess:bob", "sess:carol")
# [2, 60, -1]
time.sleep(3)
client.execute("SMEMBERS", "sessions")
# ['sess:bob', 'sess:carol']
```

Two details in that output deserve attention. `STTL` returns `-1` for `sess:carol`, which has no TTL, and the member list after three seconds has no `sess:alice`. And `SADD` is not a refresh: re-adding `sess:alice` before its 2 seconds are up returns `0` and leaves the TTL at whatever it was. Only `SREM` clears a member's TTL by removing the member, and only `SPERSIST` clears it while keeping the member.

`SADDEX` is the command the dedup-window use case wants. Adding an event ID with `SADDEX seen EX 60 MNX MEMBERS 1 evt-1` returns `1` the first time and `0` while the ID is still inside its window, so the reply itself is the seen-or-not answer, in one round trip, with no sweeper. The old shape needed a `SISMEMBER`, a decision, and a `SADD`, with a race between them.

The `STORE` commands carry expirations across. `SINTERSTORE`, `SUNIONSTORE`, and `SDIFFSTORE` copy each member's TTL into the destination set, and when a member has an expiration in more than one source set the destination gets the nearest one. `SMOVE` moves a member together with its expiration. The test suite proves both, along with the zero-TTL rule: `SEXPIRE` with `0` on the only member of a set deletes the key itself.

> [!WARNING]
> The `STORE` commands never took a `numkeys` argument. That is the sorted-set commands (`ZINTERSTORE`, `ZUNIONSTORE`, `ZDIFFSTORE`) and the `*CARD` commands. `SINTERSTORE out 2 a b` does not intersect `a` and `b`: it intersects the three keys `2`, `a`, and `b`, and since `2` does not exist the result is silently empty. No error is returned. If you are porting a `ZINTERSTORE` call, drop the count.

## What it costs

Expiry is not free, and the price is paid in memory, not in latency. The probe measures `MEMORY USAGE` and `OBJECT ENCODING` before and after one `SEXPIRE` on two small sets:

```text
intset, 200 integers:     intset 428 bytes -> hashtable 6,232 bytes (+5,804, +1356.1%)
listpack, 100 strings:    listpack 1,027 bytes -> listpackex 1,259 bytes (+232, +22.6%)
hashtable, 1000 strings:  hashtable 35,268 bytes -> hashtable 35,286 bytes (+18, +0.1%)
```

The intset number is the one to plan around. Two hundred small integers fit in 428 bytes as an `intset`; one `SEXPIRE` on one of them converts the whole set to a `hashtable` at 6,232 bytes, more than 14 times the 428 bytes it started at, and `SPERSIST` afterwards leaves it a `hashtable` at 6,214 bytes. The listpack case is gentler, 22.6 percent, because `listpackex` is the same layout with an expiry slot per entry. The hashtable case is nearly free, 18 bytes for one TTL on a 1,000-member set, because the encoding already holds expirations. The conversion cost is per set, not per member: the first TTL on any member converts the set, and further TTLs add only their own slots, roughly 13 bytes each at this scale.

For the session-list shape the comparison against the old design is a small memory cost for a large key-count win. One thousand sessions as one key each, each with `EX 3600`, used 232,016 bytes over the empty-server baseline. The same thousand sessions as one set with per-member TTLs used 244,776 bytes in a single key, 12,760 bytes more, 5.5 percent. The saving is not memory. It is that there is one key to watch, one TTL model to reason about, and no sweeper job to run, monitor, and debug at 3am.

![The old shape stores one key per session with its own expiry plus a sweeper loop; the new shape stores one set whose members each carry their own TTL.](old-vs-new.svg "One key per session plus a sweeper, against one set with per-member TTLs."){: .figure}

The rule that follows: do not put per-member TTLs on a set whose value is its compact encoding. A large intset of numeric IDs, a set of short codes you keep for membership tests, will pay the hashtable price for one TTL. If the set is already a `hashtable`, the cost is one expiry slot per member, about 13 bytes each at this scale. Check `OBJECT ENCODING` before and after, in staging, the way the probe does. One more design note: when a thousand sessions share one TTL they expire together, and the stampede that follows is the subject of [Stopping Cache Stampedes: Three Defenses Compared](/posts/cache-stampede-defenses-compared/). Jitter the per-member TTLs the same way you would jitter key TTLs.

## The three production mistakes

**1. Refreshing a member with `SADD`.** The session-refresh path is the most natural code to write and the most quietly wrong: on each request, `SADD sessions sess:alice`, expecting the member's TTL to restart. It does not. `SADD` on an existing member returns `0` and leaves the TTL exactly where it was, so the session still expires on the original schedule and the user is logged out mid-flow while the refresh code reports success. The docs state it plainly, "`SADD` leaves the TTL of an existing member untouched", and the test suite pins it: re-adding a member with a 60 second TTL leaves that TTL in place. The fix is to call `SEXPIRE` on activity, or to add with `SADDEX ... KEEPTTL` only when you mean to keep the old TTL. And do not reach for `SADDEX` as the refresh without an option: on its own it adds the member with no TTL and discards the TTL of any member it touches; only `KEEPTTL` keeps it. Audit every `SADD` in a codebase that adopts member expiry: any of them that used to mean "touch this member" now means nothing at all.

**2. Trusting `SCARD` as the live count.** `SCARD` is documented as the exception to the rule that expired members are treated as missing: it can count members that have expired but have not been reclaimed yet. The probe holds that window open with the test-only `DEBUG SET-ACTIVE-EXPIRE 0` lever and measures it directly: one second after a member's TTL passed, `SCARD` still reported `3` while `SMEMBERS` returned the two live members. With active expiry on, the default, the window is usually short, but "usually" is not a guarantee a capacity check can rest on. A gate that admits the 1,001st session because `SCARD` said 1,000, or a quorum check that counts a dead member as present, is wrong in exactly the window where it matters, under load, when the active expiry cycle is behind. Count live members with `SMEMBERS` and count in the client, or `SSCAN` the set, and treat `SCARD` as an upper bound, never as the membership.

![After one member's TTL passes, SCARD still reports 3 while SMEMBERS returns only the two live members, because the expired member has not been reclaimed yet.](scard-trap.svg "SCARD counts an expired-but-unreclaimed member; SMEMBERS does not."){: .figure}

**3. Subscribing to the wrong event and expecting the member's name.** Key expiry has trained everyone to subscribe to `expired` and read the key name from the message. Member expiry does not work that way, twice over. First, no `expired` event fires at all: the key did not expire, a member did. What fires is `sexpired`, on the key's channel, and the probe captured the exact messages: `__keyspace@0__:sessions` carried `sadd`, then `sexpire`, then `sexpired`, and `__keyevent@0__:sexpired` carried `sessions`. Second, no message anywhere names the member. The event says *something* in `sessions` expired, not what. A design that subscribes to `sexpired` expecting to clean up the expired session's sibling state, its cart, its lock, cannot work from the event alone: it must re-read the set and diff against its own copy. And like key expiry, the event carries no timing guarantee: it is generated when the member is reclaimed, lazily or by the active cycle, not at the instant the TTL reaches zero. If the consumer needs prompt, per-member notification, keep one key per item and subscribe to `expired`, where the key name *is* the item. If the consumer can poll, `STTL` plus `SMEMBERS` is the honest interface.

## Proving it works

The shipped `test_sexpire.py` runs 23 tests against a real 8.12.2 server, all passing on Python 3.12.3 with pytest 9.2.0:

```console
$ REDIS_SERVER=/path/to/redis-server python3 -m pytest test_sexpire.py -v
test_sexpire.py ......................  [100%]
23 passed in 13.31s
```

The tests cover the expiry itself (a member expires while siblings survive), the return codes (`-2`, `-1`, `0`, `1`, `2` for `SEXPIRE`, `STTL`, and `SPERSIST`), the `NX`/`XX`/`GT`/`LT` conditions, `SADDEX` with `MNX` as a dedup window, `SEXPIREAT`/`SEXPIRETIME`, millisecond precision, `SINTERSTORE` copying the nearest expiration, `SMOVE` carrying one, `SCARD` overcounting an unreclaimed member, the `sexpired` event naming the key and not the member, `ZUNION` refusing a set with member expirations, both encoding conversions, an RDB reload preserving member TTLs, and a replica receiving the TTL and dropping the member when it expired. Every test that waits for an expiry polls with a deadline instead of sleeping a fixed time. Run them with `REDIS_SERVER` pointing at your 8.12.2 build; the server tests skip with a clear message when no binary is available.

## Operating it

Member expiry adds three things to the runbook. First, watch the encoding: `OBJECT ENCODING` on your sets after enabling TTLs, and `MEMORY USAGE` on a sample, because the intset-to-hashtable jump is the kind of change that shows up as a slow memory climb after a deploy rather than an incident. Second, watch reclamation lag: `INFO stats` reports `expired_subkeys`, the count of expired members reclaimed so far, and `expired_subkeys_active`, the count the active cycle reclaimed. In this run both counters moved from 0 to 1 when a single member expired. If `SCARD` and the client-side count of `SMEMBERS` diverge for longer than a few seconds on a hot set, the active cycle is behind, and the capacity checks in mistake 2 are reading stale numbers. Third, treat `sexpired` as a hint, not a trigger: enable it with `CONFIG SET notify-keyspace-events KEA`, subscribe to `__keyevent@0__:sexpired`, and have the consumer re-read the set on every event instead of acting on the message content, because the message carries no member name.

On persistence, member expirations are stored in the [RDB snapshot](/posts/valkey-9-2-forkless-snapshots/) and replicated: `STTL` still read 3600 after a `DEBUG RELOAD`, and a replica reported the same TTL and dropped the member when it expired. On the client side, check that your client library knows the new commands before you deploy: the wire protocol is unchanged RESP, but an older client will not have `sexpire` or `saddex` methods, and calling them raw means hand-building the `MEMBERS n` argument list, which is where the off-by-one lives.

## Trade-offs and alternatives

Member expiry is the right shape when one group shares a lifecycle policy but not a lifetime: sessions in one set, a dedup window, short-lived tags. It is the wrong shape in three cases. When the set's value is a compact encoding you cannot afford to lose, keep the TTLs on keys instead; a 14x memory jump on a hot intset buys nothing. When you need prompt per-member notification with the member's identity, keep one key per item: key expiry hands you the name in the `expired` event, member expiry never does. And when the members need ordering by deadline, a sorted set with the deadline as the score is still the better structure, because `ZRANGEBYSCORE` answers "what expires next" and no set command does.

The alternatives, in short: one key per item when the item needs its own events or its own eviction; a sorted set plus a sweeper when you need ordered deadlines and can tolerate the job; hash-field expiry (`HEXPIRE`, since 7.4.0) when the group is a hash and the fields are the items; and whole-key `EXPIRE` when every member genuinely shares one lifetime, which is still the cheapest option of all. My recommendation: adopt member expiry for session lists and dedup windows, where the group is the unit and the members are independent, and leave the compact integer sets and the notification-driven designs on the shapes they already have.

## Checklist

- [ ] Run Redis 8.12.2 or later: the commands do not exist before 8.12.
- [ ] Refresh members with `SEXPIRE`, never with `SADD`.
- [ ] Read live counts from `SMEMBERS` or `SSCAN`, never from `SCARD` alone.
- [ ] Subscribe to `sexpired`, not `expired`, and re-read the set: the event names the key, not the member.
- [ ] Check `OBJECT ENCODING` and `MEMORY USAGE` before and after enabling TTLs on a set.
- [ ] Use `SADDEX ... MNX` for dedup windows, and let the reply be the answer.
- [ ] Remember `SINTERSTORE` takes no `numkeys`: `SINTERSTORE out a b`, not `SINTERSTORE out 2 a b`.
- [ ] Verify the client library has the new commands before deploying.

## References

- Redis, [What's new in Redis 8.12](https://redis.io/docs/latest/develop/whats-new/8-12/)
- Redis, [SEXPIRE](https://redis.io/docs/latest/commands/sexpire/)
- Redis, [SPERSIST](https://redis.io/docs/latest/commands/spersist/)
- Redis, [Sets: Member expiration](https://redis.io/docs/latest/develop/data-types/sets/)
- Redis, [SINTERSTORE](https://redis.io/docs/latest/commands/sinterstore/)
- Redis, [Keyspace notifications](https://redis.io/docs/latest/develop/pubsub/keyspace-notifications/)
- Redis, [HEXPIRE](https://redis.io/docs/latest/commands/hexpire/)
- Redis, [Redis 8.12.2 release](https://github.com/redis/redis/releases/tag/8.12.2)
- Redis, [Redis 8.12.1 release](https://github.com/redis/redis/releases/tag/8.12.1)
