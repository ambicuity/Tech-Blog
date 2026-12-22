---
title: "Hybrid Search in Qdrant: Dense Vectors Plus BM25"
description: >-
  Dense retrieval misses exact identifiers and BM25 misses paraphrase. Fuse both in Qdrant with prefetches and RRF, and measure the gain on labelled queries.
date: 2026-12-22 15:00:00 +0000
author: ritesh
categories: [AI, Database]
tags: [qdrant, hybrid-search, bm25, retrieval, rag, python]
kind: Guide
draft: false
cover:
  image: cover.webp
  alt: "Cover: a BM25 result list and a dense result list combined into a fused RRF top five, for hybrid search in Qdrant."
---

This article targets **Qdrant server 1.21.0** (released 2026-12-21), **qdrant-client 1.21.0**, and **Python 3.12**. The code runs the client in local in-memory mode, so every number below reproduces with no server and no embedding model: `pip install "qdrant-client==1.21.0"`, then run [hybrid_search.py](hybrid_search.py). The proofs are [test_hybrid_search.py](test_hybrid_search.py), 16 tests, all passing.

Ask a vector database for the page that mentions error code `zx4217` and dense retrieval will hand you five pages that are about the right topic and mention no code at all. Ask it for "money back for a purchase" and keyword search returns nothing, because no document contains those words. Neither retriever is broken. Each one is blind to exactly what the other sees, and a retrieval layer for a real corpus, which is full of error codes, SKUs, names, and paraphrases, needs both.

Qdrant has supported that combination since 1.10 through the Query API: run sub-queries as `prefetch` stages, then fuse their rankings. What changed in 1.21, released yesterday, is that you can finally see inside the fusion. `with_prefetch_scores` returns each point's score in every prefetch, and DBSF fusion gained per-prefetch weights. This guide builds the hybrid query, measures it on labelled queries where each retriever fails in a different way, and shows where fusion itself goes wrong.

> [!NOTE]
> **In short**
> - Dense-only retrieval scored recall@5 of 0.00 on exact-identifier queries; BM25 scored 0.00 on paraphrase queries with no token overlap. RRF fusion scored 1.00 on both, and 1.00 overall against 0.75 for each retriever alone.
> - Fuse ranks, not raw scores. Cosine similarity lives in a narrow band near 1.0 and BM25 is unbounded, so adding them lets whichever scale is larger decide. RRF uses only positions: `1 / (k + rank)`, k = 2 by default in Qdrant.
> - DBSF, which normalizes raw scores, lost the identifier queries here (0.17): BM25 returned only the exact matches, all tied, and normalization flattened that signal. Weighted DBSF (new in 1.21) recovered it, but only because the weight was chosen knowing the answer.
> - The prefetch limit is the candidate pool. Fusion reorders candidates; it cannot invent them. A prefetch limit of 2 made the third exact match unreachable no matter the fusion.
> - A text index without `scoring=True` accepts documents happily and then fails every BM25 query. Enable scoring when you create the index.

## Two retrievers, two blind spots

Dense retrieval embeds documents and queries into the same vector space and ranks by similarity, usually cosine. It is good at meaning: "money back for a purchase" lands near refund documentation even with no shared words. It is bad at exact strings. An error code, a part number, a person's name, or a rare API flag contributes almost nothing to an embedding, because the model was trained to treat near-synonyms as near-identical, and `zx4217` has no synonyms. The nearest neighbours of an identifier query are documents about the same topic, which is precisely the wrong answer when the user typed the code on purpose.

BM25, the ranking function behind most keyword search, is the mirror image. It scores documents by how often the query terms appear, weighted by how rare each term is across the corpus. A rare code appearing in three documents is a perfect BM25 query. A paraphrase sharing no token with the corpus is not a query at all; it returns an empty list. BM25 also cannot tell that "refund" and "money back" mean the same thing.

Hybrid search is the standard answer: run both, combine the rankings. The engineering questions are how to combine scores that live on incompatible scales, how many candidates each retriever should contribute, and how you know the combination is better than either part. Those are measurable questions, so the rest of this article measures them.

## The setup: a corpus where each failure is visible

The shipped corpus is deliberately synthetic, and it is worth being explicit about why. There is no embedding model in the code. Each of the 60 documents (15 each on payments, auth, storage, and network) gets a hand-built topic vector: one basis axis per topic plus seeded noise. The dense retriever therefore knows each document's topic and nothing else, which isolates the variable under study. A real embedding model would blur the lines, sometimes finding an identifier by luck and sometimes missing a paraphrase, and the comparison would measure the model instead of the fusion.

Three documents mention error code `zx4217` and two mention `qk9081`, planted across topics. Eight labelled queries cover the three kinds: two identifier queries (relevant only where the code was planted), two paraphrases with zero token overlap with the corpus ("money back for a purchase", "sign in with a fingerprint"), and four topic queries using each topic's own words. Recall@5 is the fraction of the achievable top five that is relevant, so a query with three relevant documents scores 1.00 when all three appear in the top five.

Creating the collection takes two indexes, and the second one carries the first production mistake:

```python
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
        scoring=True,   # without this, every BM25 query fails
    ),
)
```

`scoring=True` enables BM25 ranking over the field. Without it the index still exists and documents still upsert, but the first text query raises an error saying a text query needs a text index with `scoring` on the field. One of the shipped tests builds the client with scoring off and asserts that failure, because this is the kind of misconfiguration that otherwise surfaces in production as "hybrid search returns 500s" rather than at index creation. Changing the setting rebuilds the index, so decide before the corpus grows.

## The hybrid query: prefetches plus RRF

A hybrid query in Qdrant is one request with two prefetches and a fusion query on top:

```python
result = client.query_points(
    "docs",
    prefetch=[
        models.Prefetch(
            query=models.TextQuery(text="zx4217"), using="text", limit=20
        ),
        models.Prefetch(query=topic_vector, using="dense", limit=20),
    ],
    query=models.RrfQuery(rrf=models.Rrf()),
    limit=5,
)
```

Each prefetch runs independently and returns up to its limit. The main query then applies to the union of the prefetch results. With `RrfQuery`, that application is Reciprocal Rank Fusion: every document scores the sum over prefetches of `1 / (k + rank)`, with zero-based ranks and k = 2 by default in Qdrant (the original RRF paper used k = 60; Qdrant made k configurable in 1.16). Raw scores never enter the formula, which is the point. The BM25 scores in this corpus are 2.524 and the cosine scores are 0.99; any weighted sum of raw values is really a decision about which scale wins, made implicitly. RRF makes the decision explicitly, in rank space, where both retrievers speak the same language.

![For the query zx4217, the BM25 prefetch returns ids 3, 21, and 48 with score 2.524 each, the dense prefetch returns ids 4, 1, and 9 with cosine scores near 0.99, and RRF fusion produces a top five of 3, 4, 21, 1, 48 containing every exact match.](fusion-flow.svg "RRF fuses ranks, so incompatible raw scores never meet."){: .figure}

The top document, id 3, ranks first in BM25 and eleventh in dense, so it scores `1/(2+0) + 1/(2+10) = 0.5833`. A test asserts that arithmetic against the returned score, because fusion formulas are exactly the kind of thing that drifts between documentation and implementation. Note what the fused list contains: all three planted documents, plus the dense retriever's top two topic matches. For an identifier query that is the right shape. The exact matches are present, and the semantic neighbours fill the remaining slots instead of pushing the exact matches out.

## Measured: each retriever fails where the other succeeds

Running all four methods over the eight labelled queries gives:

```console
query                            kind        dense  bm25   rrf    dbsf
zx4217                           identifier  0.00   1.00   1.00   0.33
qk9081                           identifier  0.00   1.00   1.00   0.00
money back for a purchase        paraphrase  1.00   0.00   1.00   1.00
sign in with a fingerprint       paraphrase  1.00   0.00   1.00   1.00
payment charge                   topic       1.00   1.00   1.00   1.00
login token                      topic       1.00   1.00   1.00   1.00
disk volume                      topic       1.00   1.00   1.00   1.00
packet latency                   topic       1.00   1.00   1.00   1.00
mean recall@5                    all         0.75   0.75   1.00   0.79
```

The symmetry is the lesson. Dense and BM25 each average 0.75 and each scores a flat 0.00 on one query kind. RRF matches the better retriever on every kind and averages 1.00. This is a synthetic corpus built to make the blind spots total, so do not read 1.00 as a promise about your corpus. Read the shape: the failure modes are disjoint, which is the precondition for fusion to help at all. If your two retrievers fail on the same queries, fusing them buys nothing, and the only way to know is a labelled query set split by kind, like this one. The same discipline applies downstream: [tracing LLM calls](/posts/tracing-llm-calls-otel-genai/) tells you what the model did with the retrieved context, but retrieval quality has to be measured before the context is assembled.

![Grouped bars of mean recall at five: on identifier queries dense scores 0.00, BM25 1.00, RRF 1.00, DBSF 0.17; on paraphrase queries dense 1.00, BM25 0.00, RRF 1.00, DBSF 1.00; on topic queries all four score 1.00.](recall-bars.svg "Disjoint failure modes are what make fusion pay."){: .figure}

Two details in the table deserve attention. First, the paraphrase rows: BM25 returns an empty prefetch, and RRF simply falls back to the dense ranking rather than erroring or returning nothing. A test asserts the fused result equals the dense result for that query. Hybrid search degrades gracefully when one side has nothing to say, which matters for the long tail of queries that are pure identifiers or pure paraphrase. Second, the DBSF column, which is where fusion choice stops being a matter of taste.

## DBSF: when normalizing raw scores flattens the signal

Distribution-Based Score Fusion is Qdrant's other fusion method, available since 1.11. Instead of ranks, it normalizes each retriever's raw scores using the mean and standard deviation of the returned set, then sums the normalized values. The appeal is real: if your retrievers' scores carry meaningful magnitude (a BM25 score of 12 really is a stronger match than 3), DBSF preserves that information and RRF throws it away.

On the identifier queries here it fails, scoring 0.33 and 0.00. The mechanism is visible in the numbers. For `zx4217`, BM25 returns exactly three documents, all with the identical score 2.524. Normalizing a tied set gives each of them a mid-range value, because relative to each other they are unremarkable. The dense prefetch returns 20 documents whose scores cliff from 0.994 down through the 15 payments documents to 0.144 and below, and its top hits normalize to high values. Summed, the dense favourites outrank two of the three exact matches. For `qk9081`, with only two BM25 hits, both exact matches fall out of the top five entirely. Qdrant's own documentation warns that DBSF statistics come from the prefetch top-k, a small sample, and that outliers skew the normalization; this is the same warning from the other side, where a tiny tied sample carries no spread to normalize against.

Qdrant 1.21 adds weighted DBSF, one weight per prefetch, and weighting BM25 at 0.7 against dense at 0.3 does recover all three exact matches in the shipped test. Weighted RRF exists too, and weights of 3-to-1 toward BM25 put the three planted documents in the top three. Both facts come with the same caveat, which Qdrant's documentation states plainly: weights are a configuration choice to set by testing on your data, tuned on one half of an eval set and measured on the other, and hand-tuned weights without measurement are unlikely to beat the default. The weights above were chosen knowing the answer, on the same queries used to evaluate them. That is a demonstration that the knob works, not a recommendation for its setting. If you have no eval set, the documentation's advice and this measurement agree: default RRF is the safe choice, DBSF when you trust raw score magnitudes, weighted variants only with a train and validation split. Tuning against the same queries you report on inflates the result the same way [unbounded metric cardinality](/posts/opentelemetry-metric-cardinality-limits/) inflates a dashboard: the number looks precise and means less than it appears to.

## Seeing inside the fusion: with_prefetch_scores

Until 1.21, a fused result told you the final score and nothing about how it was composed. Debugging a bad ranking meant re-running each prefetch separately and hoping the separate runs matched what fusion saw. `with_prefetch_scores=True` returns, for every point, its score in each prefetch, with `None` where the point was not in that prefetch's results:

```console
zx4217 with per-prefetch scores (new in Qdrant 1.21):
  id=3   rrf=0.5833  bm25= 2.524  dense= 0.966
  id=4   rrf=0.5000  bm25=  none  dense= 0.994
  id=21  rrf=0.3333  bm25= 2.524  dense=  none
  id=1   rrf=0.3333  bm25=  none  dense= 0.990
  id=48  rrf=0.2500  bm25= 2.524  dense=  none
```

Read id 21's row: found by BM25 at the top score, absent from the dense top 20 entirely. That single row explains the whole article. It also turns fusion debugging into a query you can log: when a user reports a bad result, the per-prefetch scores say whether the document was never retrieved, retrieved by one side only, or retrieved by both and fused down. Those are three different bugs with three different fixes (indexing, retriever choice, fusion weights), and before 1.21 they were indistinguishable from the response alone. Two limits from the release: the flag works on the query and batch query endpoints but not on grouped queries, and during a rolling upgrade, points from older nodes may carry null entries for nested prefetches. Treat `None` as "not in this prefetch", which the test asserts, not as zero.

## The prefetch limit is the candidate pool

The third production mistake is sizing. Each prefetch returns at most its `limit`, and fusion only ever sees the union. Set the prefetch limit equal to the final limit, a natural-looking choice, and hybrid search degenerates into reordering: a document ranked sixth by both retrievers, which RRF would happily promote into the top five, is never fetched.

The shipped test makes the bound concrete. With a prefetch limit of 2 on the `zx4217` query, the pool is four documents (BM25's top two and dense's top two), the third planted document is unreachable, and the fused result returns four points for a limit of five. With a prefetch limit of 20, recall is 1.00. Nothing about the fusion changed; only the pool did.

![With a prefetch limit of 2 the candidate pool holds four documents and the third exact match is unreachable, recall 0.67; with a prefetch limit of 20 the pool holds the BM25 matches plus twenty dense candidates and recall is 1.00.](prefetch-limit.svg "Fusion reorders candidates; it cannot invent them."){: .figure}

How large should the pool be? Larger prefetches cost latency and, for DBSF, change the normalization statistics, which cuts both ways. A common starting point is 4x to 10x the final limit per prefetch (the code uses 20 for a final 5), then measure recall on the labelled set as you vary it. The failure to avoid is the silent one: a pool too small does not error, it just caps recall at whatever the individual retrievers already found, and the hybrid layer looks like it does nothing.

## Failure modes

| Failure | What you see | Cause | Fix |
| :--- | :--- | :--- | :--- |
| Exact-code queries return topical neighbours | Recall 0 on identifier queries, fine elsewhere | Dense-only retrieval; identifiers carry no embedding signal | Add a BM25 prefetch and fuse with RRF |
| Paraphrase queries return nothing | Empty results for natural-language questions | BM25-only retrieval; no token overlap | Add a dense prefetch; empty prefetches fuse gracefully |
| BM25 query errors, indexing worked | Error naming `scoring` on first text query | Text index created without `scoring=True` | Recreate the index with scoring enabled; it rebuilds |
| Exact matches fused out of the top five | DBSF worse than BM25 alone on rare-term queries | Tiny tied BM25 set normalized to mid-range values | Default RRF, or weighted fusion tuned on a split eval set |
| Hybrid looks identical to dense-only | Fused list equals one retriever's list | Prefetch limit equal to final limit; pool too small | Prefetch 4x to 10x the final limit, measure recall |
| Weights tuned, quality unchanged in production | Eval gains do not transfer | Tuned and measured on the same queries | Train/validation split; retune when retrievers change |
| Bad ranking, no explanation | Final score only, no composition | Pre-1.21 response, or flag not set | `with_prefetch_scores=True`; log per-prefetch scores |

## Operations notes

Log the per-prefetch scores, at least sampled, alongside the final ranking. The ratio of results found by both retrievers to results found by one is a cheap health signal: a sudden shift usually means an index, tokenizer, or embedding change, not a fusion problem. Watch the empty-prefetch rate per side for the same reason; a BM25 side that suddenly returns nothing for identifier-shaped queries points at the text index, and a dense side returning nothing points at the embedding path. Neither shows up in final-score monitoring, because fusion papers over both.

Version notes for 1.21 beyond hybrid search: HNSW index building now uses the PiPNN algorithm by default, which the release notes say builds indices several times faster, with `indexing_algorithm` and `indexing_effort` parameters to control it. That changes index build behaviour on upgrade, not query semantics, but it is worth knowing before a rolling upgrade rebuilds segments under the new default. The hybrid features used here are not new in the same way: prefetches and RRF date to 1.10, DBSF to 1.11, configurable RRF k to 1.16; weighted DBSF and `with_prefetch_scores` are the 1.21 additions. If you are on an older server, the RRF query in this article works unchanged and only the debugging flag and DBSF weights need 1.21.

## Trade-offs

Hybrid search costs a second index, a second query path, and the operational surface that comes with both: tokenizer choices, text index rebuilds, and fusion parameters to keep honest. It earns that cost when the corpus mixes exact identifiers with natural language, which describes most documentation, support, and product corpora, and it earns little when queries are uniformly one kind. The synthetic corpus here is the extreme case, with total blind spots; a production embedding model will find some identifiers and BM25 with stemming will catch morphological variants, so expect a smaller gap and measure it rather than assuming either direction.

The honest sequence is: build a labelled query set split by kind, measure each retriever alone, fuse with default RRF and a generous prefetch pool, and only then reach for weights or DBSF, tuned on half the queries and judged on the other half. Retrieval is the part of a RAG system where quality is cheapest to measure and most expensive to guess, and as of 1.21 Qdrant finally returns the per-retriever evidence needed to stop guessing.

## References

- [Hybrid Queries](https://qdrant.tech/documentation/search/hybrid-queries/), *Qdrant documentation*
- [Qdrant v1.21.0 release](https://github.com/qdrant/qdrant/releases/tag/v1.21.0), *GitHub*
- [Text Search](https://qdrant.tech/documentation/search/text-search/), *Qdrant documentation*
- Gordon V. Cormack, Charles L. A. Clarke, Stefan Buettcher, [Reciprocal Rank Fusion Outperforms Condorcet and Individual Rank Learning Methods](https://plg.uwaterloo.ca/~gvcormac/cormacksigir09-rrf.pdf), *SIGIR 2009*
