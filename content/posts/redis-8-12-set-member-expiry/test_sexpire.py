#!/usr/bin/env python3
"""Tests for Redis 8.12 set-member expiry, run against a real 8.12.2 server.

Build the server from the release source first (see sexpire_probe.py),
then run:

    REDIS_SERVER=/path/to/redis-server python3 -m pytest test_sexpire.py -v

The server tests skip with a clear message when no binary is available.
Every test that waits for an expiry polls with a deadline instead of
sleeping a fixed time, so a slow machine cannot flake the suite.
"""

import os
import socket
import time

import pytest

from sexpire_probe import (
    DEFAULT_SERVER,
    Resp,
    RedisError,
    decode,
    start_server,
    stop_server,
    wait_for_server,
)

SERVER = os.environ.get("REDIS_SERVER", DEFAULT_SERVER)


def free_port():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def wait_until(condition, timeout=10.0, interval=0.05, what="condition"):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            if condition():
                return True
        except Exception:
            pass
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {what}")


@pytest.fixture(scope="module")
def server():
    if not os.path.isfile(SERVER):
        pytest.skip(f"no Redis server binary at {SERVER}; set REDIS_SERVER")
    port = free_port()
    workdir = ("/home/hatch/workspace/goals/best-in-the-world-in-tech-ai/"
               "hidden_files/redis-build/test-work")
    proc, client = start_server(SERVER, port, workdir)
    assert decode(client.execute("INFO", "server")).split("redis_version:")[1] \
        .split("\r\n")[0].startswith("8.12"), "server is not Redis 8.12"
    yield {"proc": proc, "client": client, "port": port}
    stop_server(proc, client)


@pytest.fixture
def client(server):
    conn = Resp(port=server["port"], timeout=10.0)
    conn.execute("FLUSHALL")
    yield conn
    conn.close()


def sttl(client, key, *members):
    return client.execute("STTL", key, "MEMBERS", len(members), *members)


def test_member_expires_while_siblings_survive(client):
    client.execute("SADD", "sessions", "alice", "bob", "carol")
    assert client.execute("SEXPIRE", "sessions", 1, "MEMBERS", 1, "alice") == [1]
    wait_until(
        lambda: "alice" not in decode(client.execute("SMEMBERS", "sessions")),
        what="alice to expire",
    )
    assert sorted(decode(client.execute("SMEMBERS", "sessions"))) == ["bob", "carol"]


def test_sttl_reports_remaining_and_minus1_for_persistent(client):
    client.execute("SADD", "s", "a", "b")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    remaining = sttl(client, "s", "a", "b")
    # 59 allowed: the TTL ticks down while the two commands run.
    assert 59 <= remaining[0] <= 60
    assert remaining[1] == -1


def test_sttl_minus2_for_missing_member(client):
    client.execute("SADD", "s", "a")
    assert sttl(client, "s", "a", "ghost") == [-1, -2]


def test_sadd_leaves_ttl_untouched(client):
    client.execute("SADD", "s", "a")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    assert client.execute("SADD", "s", "a") == 0
    remaining = sttl(client, "s", "a")
    assert 59 <= remaining[0] <= 60


def test_sexpire_updates_existing_ttl(client):
    client.execute("SADD", "s", "a")
    assert client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a") == [1]
    assert client.execute("SEXPIRE", "s", 30, "MEMBERS", 1, "a") == [1]
    remaining = sttl(client, "s", "a")
    assert 29 <= remaining[0] <= 30


def test_sexpire_conditions_nx_xx_gt_lt(client):
    client.execute("SADD", "s", "a", "b")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    assert client.execute("SEXPIRE", "s", 30, "NX", "MEMBERS", 1, "a") == [0]
    assert client.execute("SEXPIRE", "s", 30, "NX", "MEMBERS", 1, "b") == [1]
    assert client.execute("SEXPIRE", "s", 90, "XX", "MEMBERS", 1, "a") == [1]
    assert client.execute("SEXPIRE", "s", 10, "GT", "MEMBERS", 1, "a") == [0]
    assert client.execute("SEXPIRE", "s", 120, "GT", "MEMBERS", 1, "a") == [1]
    assert client.execute("SEXPIRE", "s", 200, "LT", "MEMBERS", 1, "a") == [0]
    assert client.execute("SEXPIRE", "s", 100, "LT", "MEMBERS", 1, "a") == [1]
    assert client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "ghost") == [-2]


def test_sexpire_zero_removes_member(client):
    client.execute("SADD", "s", "a", "b")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    assert client.execute("SEXPIRE", "s", 0, "MEMBERS", 1, "a") == [2]
    assert decode(client.execute("SMEMBERS", "s")) == ["b"]


def test_last_member_expiry_deletes_key(client):
    client.execute("SADD", "s", "a")
    client.execute("SEXPIRE", "s", 0, "MEMBERS", 1, "a")
    assert client.execute("EXISTS", "s") == 0


def test_spersist_clears_ttl(client):
    client.execute("SADD", "s", "a")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    assert client.execute("SPERSIST", "s", "MEMBERS", 1, "a") == [1]
    assert sttl(client, "s", "a") == [-1]
    assert client.execute("SPERSIST", "s", "MEMBERS", 1, "a") == [-1]
    assert client.execute("SPERSIST", "s", "MEMBERS", 1, "ghost") == [-2]


def test_saddex_adds_with_ttl_and_mnx_dedup(client):
    assert client.execute(
        "SADDEX", "seen", "EX", 60, "MNX", "MEMBERS", 1, "evt-1") == 1
    assert client.execute(
        "SADDEX", "seen", "EX", 60, "MNX", "MEMBERS", 1, "evt-1") == 0
    remaining = sttl(client, "seen", "evt-1")
    assert 59 <= remaining[0] <= 60


def test_sexpireat_and_sexpiretime(client):
    client.execute("SADD", "s", "a", "b")
    future = int(time.time()) + 3600
    assert client.execute("SEXPIREAT", "s", future, "MEMBERS", 1, "a") == [1]
    assert client.execute("SEXPIRETIME", "s", "MEMBERS", 2, "a", "b") == [future, -1]


def test_spexpire_spttl_milliseconds(client):
    client.execute("SADD", "s", "a")
    assert client.execute("SPEXPIRE", "s", 60000, "MEMBERS", 1, "a") == [1]
    remaining = client.execute("SPTTL", "s", "MEMBERS", 1, "a")[0]
    assert 59000 < remaining <= 60000


def test_sinterstore_copies_expiration(client):
    client.execute("SADD", "a", "x", "y")
    client.execute("SADD", "b", "x", "z")
    client.execute("SEXPIRE", "a", 60, "MEMBERS", 1, "x")
    client.execute("SINTERSTORE", "out", "a", "b")
    remaining = sttl(client, "out", "x")
    assert 59 <= remaining[0] <= 60


def test_smove_carries_expiration(client):
    client.execute("SADD", "src", "x")
    client.execute("SADD", "dst", "y")
    client.execute("SEXPIRE", "src", 60, "MEMBERS", 1, "x")
    assert client.execute("SMOVE", "src", "dst", "x") == 1
    remaining = sttl(client, "dst", "x")
    assert 59 <= remaining[0] <= 60


def test_scard_counts_unreclaimed_member(client):
    # Hold the reclamation window open with the test-only DEBUG lever, so
    # the overcount is deterministic instead of a race.
    client.execute("DEBUG", "SET-ACTIVE-EXPIRE", 0)
    try:
        client.execute("SADD", "trap", "a", "b", "c")
        client.execute("SEXPIRE", "trap", 1, "MEMBERS", 1, "a")
        time.sleep(1.5)
        assert client.execute("SCARD", "trap") == 3
        assert sorted(decode(client.execute("SMEMBERS", "trap"))) == ["b", "c"]
    finally:
        client.execute("DEBUG", "SET-ACTIVE-EXPIRE", 1)
    wait_until(lambda: client.execute("SCARD", "trap") == 2,
               what="active expiry to reclaim the member")


def test_sexpired_event_names_key_not_member(server, client):
    port = server["port"]
    client.execute("CONFIG", "SET", "notify-keyspace-events", "KEA")
    sub = Resp(port=port, timeout=5.0)
    try:
        sub.execute("PSUBSCRIBE", "__keyspace@0__:sessions",
                    "__keyevent@0__:sexpired", "__keyevent@0__:expired")
        for _ in range(2):  # execute() already consumed the first confirmation
            sub.read_message(timeout=5.0)
        client.execute("SADD", "sessions", "alice", "bob")
        client.execute("SEXPIRE", "sessions", 1, "MEMBERS", 1, "alice")
        seen = []
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            try:
                msg = sub.read_message(timeout=1.0)
            except (OSError, RedisError):
                continue
            seen.append([decode(v) for v in msg])
            pmsgs = [m for m in seen if m[0] == "pmessage"]
            if (any(m[2] == "__keyspace@0__:sessions" and m[3] == "sexpired"
                    for m in pmsgs)
                    and any(m[2] == "__keyevent@0__:sexpired"
                            and m[3] == "sessions" for m in pmsgs)):
                break
        keyspace = [m for m in seen if m[0] == "pmessage"]
        assert any(m[2] == "__keyspace@0__:sessions" and m[3] == "sexpired"
                   for m in keyspace)
        assert any(m[2] == "__keyevent@0__:sexpired" and m[3] == "sessions"
                   for m in keyspace)
        assert not any("alice" in str(m) for m in keyspace)
        assert not any(m[3] == "expired" for m in keyspace)
    finally:
        sub.close()
        client.execute("CONFIG", "SET", "notify-keyspace-events", "")


def test_last_member_expiry_fires_sexpired_and_del_not_expired(server, client):
    port = server["port"]
    client.execute("CONFIG", "SET", "notify-keyspace-events", "KEA")
    sub = Resp(port=port, timeout=5.0)
    try:
        sub.execute("PSUBSCRIBE", "__keyspace@0__:solo",
                    "__keyevent@0__:sexpired", "__keyevent@0__:expired")
        for _ in range(2):  # execute() already consumed the first confirmation
            sub.read_message(timeout=5.0)
        client.execute("SADD", "solo", "only")
        client.execute("SEXPIRE", "solo", 1, "MEMBERS", 1, "only")
        wait_until(lambda: not client.execute("EXISTS", "solo"),
                   what="last member to expire and the key to be removed")
        seen = []
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            try:
                msg = sub.read_message(timeout=1.0)
            except (OSError, RedisError):
                continue
            seen.append([decode(v) for v in msg])
        pmsgs = [m for m in seen if m[0] == "pmessage"]
        assert any(m[2] == "__keyspace@0__:solo" and m[3] == "sexpired"
                   for m in pmsgs)
        assert any(m[2] == "__keyspace@0__:solo" and m[3] == "del"
                   for m in pmsgs)
        assert not any(m[3] == "expired" for m in pmsgs)
    finally:
        sub.close()
        client.execute("CONFIG", "SET", "notify-keyspace-events", "")


def test_zunion_errors_on_set_with_member_expiry(client):
    client.execute("SADD", "s", "a")
    client.execute("SADD", "z", "a")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    with pytest.raises(RedisError):
        client.execute("ZUNION", 2, "s", "z")


def test_intset_converts_to_hashtable_and_stays(client):
    members = [str(i) for i in range(200)]
    client.execute("SADD", "nums", *members)
    assert decode(client.execute("OBJECT", "ENCODING", "nums")) == "intset"
    before = client.execute("MEMORY", "USAGE", "nums")
    client.execute("SEXPIRE", "nums", 3600, "MEMBERS", 1, members[0])
    assert decode(client.execute("OBJECT", "ENCODING", "nums")) == "hashtable"
    after = client.execute("MEMORY", "USAGE", "nums")
    assert after > before * 5
    client.execute("SPERSIST", "nums", "MEMBERS", 1, members[0])
    assert decode(client.execute("OBJECT", "ENCODING", "nums")) == "hashtable"


def test_listpack_converts_to_listpackex_and_stays(client):
    members = [f"user:{i:03d}" for i in range(100)]
    client.execute("SADD", "users", *members)
    assert decode(client.execute("OBJECT", "ENCODING", "users")) == "listpack"
    before = client.execute("MEMORY", "USAGE", "users")
    client.execute("SEXPIRE", "users", 3600, "MEMBERS", 1, members[0])
    assert decode(client.execute("OBJECT", "ENCODING", "users")) == "listpackex"
    after = client.execute("MEMORY", "USAGE", "users")
    assert after > before
    client.execute("SPERSIST", "users", "MEMBERS", 1, members[0])
    assert decode(client.execute("OBJECT", "ENCODING", "users")) == "listpackex"


def test_srem_clears_expiration(client):
    client.execute("SADD", "s", "a")
    client.execute("SEXPIRE", "s", 60, "MEMBERS", 1, "a")
    client.execute("SREM", "s", "a")
    client.execute("SADD", "s", "a")
    assert sttl(client, "s", "a") == [-1]


def test_rdb_reload_preserves_member_ttl(client):
    client.execute("SADD", "sessions", "alice", "bob")
    client.execute("SEXPIRE", "sessions", 3600, "MEMBERS", 1, "alice")
    client.execute("DEBUG", "RELOAD")
    remaining = sttl(client, "sessions", "alice", "bob")
    assert 3590 < remaining[0] <= 3600
    assert remaining[1] == -1


def test_replica_receives_member_expiry(server):
    import subprocess

    base = ("/home/hatch/workspace/goals/best-in-the-world-in-tech-ai/"
            "hidden_files/redis-build/test-work")
    primary_port = server["port"]
    replica_port = free_port()
    replica_dir = os.path.join(base, f"replica-{replica_port}")
    os.makedirs(replica_dir, exist_ok=True)
    proc = subprocess.Popen(
        [
            SERVER,
            "--port", str(replica_port),
            "--bind", "127.0.0.1",
            "--save", "",
            "--appendonly", "no",
            "--daemonize", "no",
            "--enable-debug-command", "local",
            "--replicaof", "127.0.0.1", str(primary_port),
            "--dir", replica_dir,
            "--logfile", os.path.join(replica_dir, "redis.log"),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    replica = wait_for_server(replica_port)
    try:
        wait_for = wait_until(
            lambda: replica.execute("INFO", "replication")
            .split(b"role:")[1].split(b"\r\n")[0] == b"slave",
            timeout=10.0, what="replica to report role slave",
        )
        primary = server["client"]
        primary.execute("FLUSHALL")
        primary.execute("SADD", "sessions", "alice", "bob")
        primary.execute("SEXPIRE", "sessions", 3600, "MEMBERS", 1, "alice")
        wait_until(
            lambda: 3590 < sttl(replica, "sessions", "alice")[0] <= 3600,
            timeout=10.0, what="replica to receive the member TTL",
        )
        primary.execute("SEXPIRE", "sessions", 1, "MEMBERS", 1, "alice")
        wait_until(
            lambda: "alice" not in decode(replica.execute("SMEMBERS", "sessions")),
            timeout=10.0, what="replica to drop the expired member",
        )
        assert decode(replica.execute("SMEMBERS", "sessions")) == ["bob"]
    finally:
        try:
            replica.execute("SHUTDOWN", "NOSAVE")
        except (OSError, RedisError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        replica.close()
