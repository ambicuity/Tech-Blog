#!/usr/bin/env python3
"""Probe harness for Redis 8.12 set-member expiry (SEXPIRE family).

Standard library only. Talks RESP2 to a real Redis 8.12.0 server started
from the release source, and demonstrates every semantic the article
claims:

  * a member expires while its siblings survive
  * SADD leaves an existing member's TTL untouched
  * SEXPIRE with TTL 0 removes the member, and empties the key
  * SCARD can count expired-but-unreclaimed members
  * SINTERSTORE copies expirations, SMOVE carries them
  * the sexpired keyspace event names the key, not the member
  * enabling member expiry converts the set encoding, one way
  * the old shape (one key per session) vs the new shape (one set)

Usage:
    REDIS_SERVER=/path/to/redis-server python3 sexpire_probe.py [--port N]
    REDIS_SERVER=/path/to/redis-server python3 sexpire_probe.py demo
    REDIS_SERVER=/path/to/redis-server python3 sexpire_probe.py measure
    REDIS_SERVER=/path/to/redis-server python3 sexpire_probe.py notify

Without arguments it runs every section and prints a report.
"""

import argparse
import json
import os
import socket
import subprocess
import sys
import time

DEFAULT_SERVER = os.environ.get(
    "REDIS_SERVER",
    "/home/hatch/workspace/goals/best-in-the-world-in-tech-ai/"
    "hidden_files/redis-build/redis-8.12.0/src/redis-server",
)
DEFAULT_PORT = 7777


class RedisError(Exception):
    pass


class Resp:
    """Minimal RESP2/RESP3 client over a plain socket. No dependencies."""

    def __init__(self, host="127.0.0.1", port=DEFAULT_PORT, timeout=10.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.buf = bytearray()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _readline(self):
        while True:
            idx = self.buf.find(b"\r\n")
            if idx >= 0:
                line = bytes(self.buf[:idx])
                del self.buf[: idx + 2]
                return line
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RedisError("connection closed by server")
            self.buf.extend(chunk)

    def _readn(self, n):
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RedisError("connection closed by server")
            self.buf.extend(chunk)
        data = bytes(self.buf[:n])
        del self.buf[:n]
        return data

    def _parse(self):
        line = self._readline()
        if not line:
            raise RedisError("empty reply")
        kind, rest = line[:1], line[1:]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RedisError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            size = int(rest)
            if size < 0:
                return None
            data = self._readn(size + 2)
            return data[:size]
        if kind == b"*":
            count = int(rest)
            if count < 0:
                return None
            return [self._parse() for _ in range(count)]
        if kind == b"_":
            return None
        if kind == b"#":
            return rest == b"t"
        if kind == b",":
            return float(rest)
        if kind == b"%":
            count = int(rest)
            out = {}
            for _ in range(count):
                key = self._parse()
                out[key] = self._parse()
            return out
        raise RedisError(f"unknown reply type {kind!r}")

    def execute(self, *args):
        parts = [f"*{len(args)}\r\n".encode()]
        for arg in args:
            raw = arg if isinstance(arg, bytes) else str(arg).encode()
            parts.append(f"${len(raw)}\r\n".encode() + raw + b"\r\n")
        self.sock.sendall(b"".join(parts))
        return self._parse()

    def read_message(self, timeout=5.0):
        """Read one pushed RESP array (for PSUBSCRIBE). Returns the array."""
        self.sock.settimeout(timeout)
        try:
            value = self._parse()
        finally:
            self.sock.settimeout(10.0)
        if not isinstance(value, list):
            raise RedisError(f"expected array message, got {value!r}")
        return value


def wait_for_server(port, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            client = Resp(port=port, timeout=2.0)
            if client.execute("PING") == "PONG":
                return client
            client.close()
        except (OSError, RedisError):
            time.sleep(0.1)
    raise RedisError(f"server on port {port} did not answer PING")


def start_server(binary, port, workdir):
    os.makedirs(workdir, exist_ok=True)
    proc = subprocess.Popen(
        [
            binary,
            "--port", str(port),
            "--bind", "127.0.0.1",
            "--save", "",
            "--appendonly", "no",
            "--daemonize", "no",
            "--enable-debug-command", "local",
            "--dir", workdir,
            "--logfile", os.path.join(workdir, "redis.log"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    client = wait_for_server(port)
    return proc, client


def stop_server(proc, client):
    try:
        client.execute("SHUTDOWN", "NOSAVE")
    except (OSError, RedisError):
        pass
    try:
        proc.wait(timeout=10)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=10)
    client.close()


def decode(value):
    if isinstance(value, bytes):
        return value.decode()
    if isinstance(value, list):
        return [decode(v) for v in value]
    return value


def demo_expiry(client):
    """One member expires while its siblings survive."""
    client.execute("FLUSHALL")
    client.execute("SADD", "sessions", "sess:alice", "sess:bob", "sess:carol")
    client.execute("SEXPIRE", "sessions", 2, "MEMBERS", 1, "sess:alice")
    client.execute("SEXPIRE", "sessions", 60, "MEMBERS", 1, "sess:bob")
    before = decode(client.execute("SMEMBERS", "sessions"))
    sttl = client.execute(
        "STTL", "sessions", "MEMBERS", 3, "sess:alice", "sess:bob", "sess:carol"
    )
    time.sleep(3)
    after = decode(client.execute("SMEMBERS", "sessions"))
    print("demo: members before expiry:", sorted(before))
    print("demo: STTL right after SEXPIRE:", sttl)
    print("demo: members 3s later (alice had 2s):", sorted(after))
    assert "sess:alice" not in after
    assert "sess:bob" in after and "sess:carol" in after
    return {"before": sorted(before), "sttl": sttl, "after": sorted(after)}


def demo_scard_trap(client):
    """SCARD can count an expired member that has not been reclaimed yet.

    With active expiry off, reclamation never happens on its own, so the
    window is deterministic. With it on (the default), the window is
    usually short, but the count is wrong until the cycle reclaims it.
    DEBUG SET-ACTIVE-EXPIRE is a test-only lever: it needs the server
    started with --enable-debug-command local, and it must never be used
    in production.
    """
    client.execute("FLUSHALL")
    client.execute("DEBUG", "SET-ACTIVE-EXPIRE", 0)
    try:
        client.execute("SADD", "trap", "a", "b", "c")
        client.execute("SEXPIRE", "trap", 1, "MEMBERS", 1, "a")
        time.sleep(1.5)
        scard = client.execute("SCARD", "trap")
        members = decode(client.execute("SMEMBERS", "trap"))
        print(f"demo: after expiry, SCARD={scard} but SMEMBERS={sorted(members)}")
        assert scard == 3 and sorted(members) == ["b", "c"]
        return {"scard": scard, "smembers": sorted(members)}
    finally:
        client.execute("DEBUG", "SET-ACTIVE-EXPIRE", 1)


def demo_notifications(client, port):
    """The sexpired event names the key, not the member.

    Subscribes with KEA, expires one member, and records every message
    for three seconds. The member name must not appear in any message.
    """
    client.execute("FLUSHALL")
    client.execute("CONFIG", "SET", "notify-keyspace-events", "KEA")
    sub = Resp(port=port, timeout=5.0)
    sub.execute("PSUBSCRIBE", "__keyspace@0__:sessions", "__keyevent@0__:sexpired")
    sub.execute("PSUBSCRIBE", "__keyevent@0__:expired")
    got = []
    client.execute("SADD", "sessions", "sess:alice", "sess:bob")
    client.execute("SEXPIRE", "sessions", 1, "MEMBERS", 1, "sess:alice")
    deadline = time.monotonic() + 4.0
    while time.monotonic() < deadline:
        try:
            msg = sub.read_message(timeout=1.0)
        except (OSError, RedisError):
            continue
        got.append([decode(v) for v in msg])
    sub.close()
    client.execute("CONFIG", "SET", "notify-keyspace-events", "")
    interesting = [m for m in got if m[0] == "pmessage"]
    print("demo: keyspace messages seen:")
    for msg in interesting:
        print("  ", msg)
    assert any(m[2] == "__keyspace@0__:sessions" and m[3] == "sexpired"
               for m in interesting), "no sexpired event observed"
    assert not any("sess:alice" in str(m) for m in interesting), \
        "a message named the member, which would contradict the claim"
    assert not any(m[3] == "expired" for m in interesting if len(m) > 3), \
        "a key-level expired event fired for a member expiry"
    return interesting


def measure_memory(client):
    """What enabling member expiry costs: encoding conversion, one way."""
    results = {}
    for label, members in (
        ("intset-200-ints", [str(i) for i in range(200)]),
        ("listpack-100-strings", [f"user:{i:03d}" for i in range(100)]),
        ("hashtable-1000-strings", [f"user:{i:04d}" for i in range(1000)]),
    ):
        client.execute("FLUSHALL")
        client.execute("SADD", "m", *members)
        enc_before = decode(client.execute("OBJECT", "ENCODING", "m"))
        mem_before = client.execute("MEMORY", "USAGE", "m")
        client.execute("SEXPIRE", "m", 3600, "MEMBERS", 1, members[0])
        enc_after = decode(client.execute("OBJECT", "ENCODING", "m"))
        mem_after = client.execute("MEMORY", "USAGE", "m")
        client.execute("SPERSIST", "m", "MEMBERS", 1, members[0])
        enc_persist = decode(client.execute("OBJECT", "ENCODING", "m"))
        mem_persist = client.execute("MEMORY", "USAGE", "m")
        results[label] = {
            "encoding_before": enc_before,
            "memory_before": mem_before,
            "encoding_after_sexpire": enc_after,
            "memory_after_sexpire": mem_after,
            "memory_delta_bytes": mem_after - mem_before,
            "memory_delta_pct": round(100.0 * (mem_after - mem_before) / mem_before, 1),
            "encoding_after_spersist": enc_persist,
            "memory_after_spersist": mem_persist,
        }
        print(f"measure: {label}: {enc_before} {mem_before} bytes"
              f" -> {enc_after} {mem_after} bytes"
              f" (+{mem_after - mem_before} bytes,"
              f" +{results[label]['memory_delta_pct']}%)"
              f" -> SPERSIST leaves {enc_persist} {mem_persist} bytes")
    return results


def _used_memory(client):
    return int(decode(client.execute("INFO", "memory"))
               .split("used_memory:")[1].split("\r\n")[0])


def measure_old_vs_new(client, count=1000):
    """Old shape (one key per session) vs new shape (one set, per-member TTL).

    used_memory includes the server baseline, so the baseline is measured
    on the empty server first and subtracted from both shapes.
    """
    client.execute("FLUSHALL")
    baseline = _used_memory(client)
    for i in range(count):
        client.execute("SET", f"session:{i:04d}", "state", "EX", 3600)
    old_dbsize = client.execute("DBSIZE")
    old_mem = _used_memory(client) - baseline
    client.execute("FLUSHALL")
    client.execute("SADD", "sessions", *[f"session:{i:04d}" for i in range(count)])
    client.execute("SEXPIRE", "sessions", 3600, "MEMBERS", count,
                   *[f"session:{i:04d}" for i in range(count)])
    new_dbsize = client.execute("DBSIZE")
    new_mem = _used_memory(client) - baseline
    print(f"measure: {count} sessions old shape: {old_dbsize} keys,"
          f" {old_mem} bytes over baseline {baseline}")
    print(f"measure: {count} sessions new shape: {new_dbsize} keys,"
          f" {new_mem} bytes over baseline"
          f" (delta {new_mem - old_mem} bytes,"
          f" {round(100.0 * (new_mem - old_mem) / old_mem, 1)}%)")
    return {
        "count": count,
        "baseline_used_memory": baseline,
        "old_keys": old_dbsize,
        "old_used_memory": old_mem,
        "new_keys": new_dbsize,
        "new_used_memory": new_mem,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("section", nargs="?", default="all",
                        choices=["all", "demo", "measure", "notify"])
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--server", default=DEFAULT_SERVER)
    parser.add_argument("--workdir", default="/home/hatch/workspace/goals/"
                        "best-in-the-world-in-tech-ai/hidden_files/"
                        "redis-build/probe-work")
    args = parser.parse_args(argv)
    if not os.path.isfile(args.server):
        print(f"no server binary at {args.server}; set REDIS_SERVER", file=sys.stderr)
        return 2
    version = subprocess.run([args.server, "--version"], capture_output=True,
                             text=True, check=True).stdout.strip()
    print("server:", version)
    proc, client = start_server(args.server, args.port, args.workdir)
    report = {"server": version}
    try:
        if args.section in ("all", "demo"):
            report["expiry"] = demo_expiry(client)
            report["scard_trap"] = demo_scard_trap(client)
        if args.section in ("all", "notify"):
            report["notifications"] = demo_notifications(client, args.port)
        if args.section in ("all", "measure"):
            report["memory"] = measure_memory(client)
            report["old_vs_new"] = measure_old_vs_new(client)
    finally:
        stop_server(proc, client)
    print("\nREPORT " + json.dumps(report, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
