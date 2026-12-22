"""Hybrid search in Qdrant: dense vectors plus BM25, fused with RRF.

Pinned versions: Qdrant server 1.21.0 (2026-12-21), qdrant-client 1.21.0,
Python 3.12. The client runs in local (in-memory) mode, so this file needs
no server:  pip install "qdrant-client==1.21.0" && python hybrid_search.py

There is deliberately no embedding model here. Each document vector is a
hand-built topic vector (one basis axis per topic, plus seeded noise), so
the dense retriever knows the topic and nothing else. That is the point:
it isolates what each retriever can and cannot see. BM25 sees exact
tokens such as the error codes zx4217 and qk9081 and nothing about
meaning; the dense vector sees the topic and nothing about exact tokens.
Fusion is then measured, not asserted.
"""

import random

from qdrant_client import QdrantClient, models

TOPICS = ["payments", "auth", "storage", "network"]
WORDS = {
    "payments": "payment charge refund invoice billing card checkout payout ledger",
    "auth": "login token session password oauth permission user credential",
    "storage": "disk volume snapshot backup replica shard compaction wal",
    "network": "packet latency routing dns tcp connection timeout retry",
}
# Error codes planted in a few documents, across topics. Only BM25 can
# find these by the code itself; the topic vector does not encode them.
PLANTED = {2: "zx4217", 20: "zx4217", 47: "zx4217", 8: "qk9081", 35: "qk9081"}


def build_corpus():
    """60 documents, 15 per topic, deterministic under seed 42."""
    rng = random.Random(42)
    docs = []
    next_id = 1
    for topic_index, topic in enumerate(TOPICS):
        for section in range(15):
            vector = [rng.gauss(0, 0.08) for _ in range(8)]
            vector[topic_index] += 1.0
            words = WORDS[topic].split()
            rng.shuffle(words)
            text = " ".join(words[:5]) + f" guide {topic} operations handbook section {section}"
            docs.append(
                {"id": next_id, "topic": topic, "text": text, "vector": vector}
            )
            next_id += 1
    for index, code in PLANTED.items():
        docs[index]["text"] += f" error {code} remediation steps"
    return docs


def build_client(docs, scoring=True):
    """Local-mode client with a dense vector and a BM25-scored text index.

    scoring=True is load-bearing: without it the text index exists but a
    TextQuery fails, because BM25 ranking was never enabled on the field.
    """
    client = QdrantClient(":memory:")
    client.create_collection(
        "docs",
        vectors_config={
            "dense": models.VectorParams(size=8, distance=models.Distance.COSINE)
        },
    )
    client.create_payload_index(
        "docs",
        field_name="text",
        field_schema=models.TextIndexParams(
            type="text",
            tokenizer=models.TokenizerType.WORD,
            lowercase=True,
            scoring=scoring,
        ),
    )
    client.upsert(
        "docs",
        [
            models.PointStruct(
                id=d["id"],
                vector={"dense": d["vector"]},
                payload={"text": d["text"], "topic": d["topic"]},
            )
            for d in docs
        ],
    )
    return client


def topic_vector(topic_index):
    vector = [0.0] * 8
    vector[topic_index] = 1.0
    return vector


def prefetches(text, topic_index, limit=20):
    """One BM25 prefetch and one dense prefetch, BM25 first.

    Order matters for weighted fusion: weights are positional, one per
    prefetch, in this order.
    """
    return [
        models.Prefetch(
            query=models.TextQuery(text=text), using="text", limit=limit
        ),
        models.Prefetch(query=topic_vector(topic_index), using="dense", limit=limit),
    ]


def search(client, method, text, topic_index, limit=5, prefetch_limit=20):
    """Run one of dense, bm25, rrf, dbsf and return the ranked ids."""
    if method == "dense":
        result = client.query_points(
            "docs", query=topic_vector(topic_index), using="dense", limit=limit
        )
    elif method == "bm25":
        result = client.query_points(
            "docs", query=models.TextQuery(text=text), using="text", limit=limit
        )
    elif method == "rrf":
        result = client.query_points(
            "docs",
            prefetch=prefetches(text, topic_index, prefetch_limit),
            query=models.RrfQuery(rrf=models.Rrf()),
            limit=limit,
        )
    elif method == "dbsf":
        result = client.query_points(
            "docs",
            prefetch=prefetches(text, topic_index, prefetch_limit),
            query=models.FusionQuery(fusion=models.Fusion.DBSF),
            limit=limit,
        )
    else:
        raise ValueError(f"unknown method {method!r}")
    return [point.id for point in result.points]


def queries(docs):
    """Labelled queries: (name, kind, text, topic_index, relevant_ids).

    Identifier queries are relevant only where the code was planted.
    Paraphrase queries share no token with any document, so BM25 has
    nothing to match; relevance is the whole topic. Topic queries use
    the topic's own words, which both retrievers can see.
    """
    by_code = {}
    for index, code in PLANTED.items():
        by_code.setdefault(code, []).append(docs[index]["id"])
    labelled = [
        ("zx4217", "identifier", "zx4217", 0, by_code["zx4217"]),
        ("qk9081", "identifier", "qk9081", 1, by_code["qk9081"]),
        ("money back for a purchase", "paraphrase", "money back for a purchase", 0,
         [d["id"] for d in docs if d["topic"] == "payments"]),
        ("sign in with a fingerprint", "paraphrase", "sign in with a fingerprint", 1,
         [d["id"] for d in docs if d["topic"] == "auth"]),
    ]
    for topic_index, topic in enumerate(TOPICS):
        first_two = " ".join(WORDS[topic].split()[:2])
        labelled.append(
            (first_two, "topic", first_two, topic_index,
             [d["id"] for d in docs if d["topic"] == topic])
        )
    return labelled


def recall_at(got, relevant, limit=5):
    """Fraction of the achievable top-`limit` that is relevant."""
    return len(set(got) & set(relevant)) / min(len(relevant), limit)


def evaluate(client, docs):
    """Mean recall@5 per method, overall and by query kind."""
    methods = ["dense", "bm25", "rrf", "dbsf"]
    totals = {m: [] for m in methods}
    by_kind = {}
    rows = []
    for name, kind, text, topic_index, relevant in queries(docs):
        row = {"query": name, "kind": kind}
        for method in methods:
            got = search(client, method, text, topic_index)
            score = recall_at(got, relevant)
            row[method] = score
            totals[method].append(score)
            by_kind.setdefault(kind, {m: [] for m in methods})[method].append(score)
        rows.append(row)
    summary = {m: sum(v) / len(v) for m, v in totals.items()}
    kind_summary = {
        kind: {m: sum(v) / len(v) for m, v in scores.items()}
        for kind, scores in by_kind.items()
    }
    return rows, summary, kind_summary


def main():
    docs = build_corpus()
    client = build_client(docs)
    rows, summary, kind_summary = evaluate(client, docs)
    print(f"{'query':32s} {'kind':11s} dense  bm25   rrf    dbsf")
    for row in rows:
        print(
            f"{row['query']:32s} {row['kind']:11s} "
            f"{row['dense']:.2f}   {row['bm25']:.2f}   {row['rrf']:.2f}   {row['dbsf']:.2f}"
        )
    print(
        f"{'mean recall@5':32s} {'all':11s} "
        + "   ".join(f"{summary[m]:.2f}" for m in ["dense", "bm25", "rrf", "dbsf"])
    )
    for kind in ["identifier", "paraphrase", "topic"]:
        scores = kind_summary[kind]
        print(
            f"{'mean recall@5':32s} {kind:11s} "
            + "   ".join(f"{scores[m]:.2f}" for m in ["dense", "bm25", "rrf", "dbsf"])
        )

    print("\nzx4217 with per-prefetch scores (new in Qdrant 1.21):")
    result = client.query_points(
        "docs",
        prefetch=prefetches("zx4217", 0),
        query=models.RrfQuery(rrf=models.Rrf()),
        limit=5,
        with_prefetch_scores=True,
    )
    for point in result.points:
        parts = [
            "  none" if entry is None else f"{entry.score:6.3f}"
            for entry in (point.prefetch or [])
        ]
        print(f"  id={point.id:<3d} rrf={point.score:.4f}  bm25={parts[0]}  dense={parts[1]}")


if __name__ == "__main__":
    main()
