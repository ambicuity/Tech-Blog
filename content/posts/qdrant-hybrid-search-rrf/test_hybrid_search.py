"""Proving tests for hybrid_search.py.

Run: pip install "qdrant-client==1.21.0" && python -m unittest -v
"""

import unittest

from qdrant_client import models

from hybrid_search import (
    PLANTED,
    build_client,
    build_corpus,
    evaluate,
    prefetches,
    recall_at,
    search,
)


class HybridSearchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = build_corpus()
        cls.client = build_client(cls.docs)
        cls.rows, cls.summary, cls.by_kind = evaluate(cls.client, cls.docs)

    def test_corpus_shape(self):
        self.assertEqual(len(self.docs), 60)
        for topic in ["payments", "auth", "storage", "network"]:
            self.assertEqual(
                sum(1 for d in self.docs if d["topic"] == topic), 15
            )

    def test_dense_misses_identifiers(self):
        self.assertEqual(self.by_kind["identifier"]["dense"], 0.0)

    def test_bm25_finds_identifiers(self):
        self.assertEqual(self.by_kind["identifier"]["bm25"], 1.0)

    def test_bm25_misses_paraphrases(self):
        self.assertEqual(self.by_kind["paraphrase"]["bm25"], 0.0)

    def test_dense_finds_paraphrases(self):
        self.assertEqual(self.by_kind["paraphrase"]["dense"], 1.0)

    def test_rrf_matches_the_better_retriever_everywhere(self):
        for kind in ["identifier", "paraphrase", "topic"]:
            self.assertEqual(self.by_kind[kind]["rrf"], 1.0)

    def test_rrf_beats_each_single_retriever_overall(self):
        self.assertEqual(self.summary["rrf"], 1.0)
        self.assertEqual(self.summary["dense"], 0.75)
        self.assertEqual(self.summary["bm25"], 0.75)

    def test_dbsf_flattens_tied_bm25_scores(self):
        # BM25 returns only the planted documents, all with the same
        # score, so DBSF normalization gives them a mid-range value and
        # the dense top hits outrank two of the three exact matches.
        self.assertLess(self.by_kind["identifier"]["dbsf"], 0.5)
        got = search(self.client, "dbsf", "qk9081", 1)
        planted = [self.docs[i]["id"] for i, c in PLANTED.items() if c == "qk9081"]
        self.assertEqual(set(got) & set(planted), set())

    def test_weighted_dbsf_recovers_identifiers(self):
        result = self.client.query_points(
            "docs",
            prefetch=prefetches("zx4217", 0),
            query=models.DbsfQuery(dbsf=models.Dbsf(weights=[0.7, 0.3])),
            limit=5,
        )
        planted = [self.docs[i]["id"] for i, c in PLANTED.items() if c == "zx4217"]
        self.assertEqual(recall_at([p.id for p in result.points], planted), 1.0)

    def test_weighted_rrf_reorders_toward_bm25(self):
        result = self.client.query_points(
            "docs",
            prefetch=prefetches("zx4217", 0),
            query=models.RrfQuery(rrf=models.Rrf(weights=[3.0, 1.0])),
            limit=5,
        )
        planted = [self.docs[i]["id"] for i, c in PLANTED.items() if c == "zx4217"]
        self.assertEqual([p.id for p in result.points[:3]], planted)

    def test_prefetch_limit_bounds_recall(self):
        # With a prefetch limit of 2, fusion can only reorder four
        # candidates; the third planted document is unreachable.
        got = search(self.client, "rrf", "zx4217", 0, prefetch_limit=2)
        planted = [self.docs[i]["id"] for i, c in PLANTED.items() if c == "zx4217"]
        self.assertLess(recall_at(got, planted), 1.0)
        got = search(self.client, "rrf", "zx4217", 0, prefetch_limit=20)
        self.assertEqual(recall_at(got, planted), 1.0)

    def test_rrf_score_matches_formula(self):
        # Default k=2, zero-based ranks: a document ranked first by BM25
        # and eleventh by dense scores 1/(2+0) + 1/(2+10) = 0.5833.
        result = self.client.query_points(
            "docs",
            prefetch=prefetches("zx4217", 0),
            query=models.RrfQuery(rrf=models.Rrf()),
            limit=5,
        )
        top = result.points[0]
        self.assertEqual(top.id, self.docs[2]["id"])
        self.assertAlmostEqual(top.score, 1 / 2 + 1 / 12, places=4)

    def test_with_prefetch_scores_shows_each_retriever(self):
        result = self.client.query_points(
            "docs",
            prefetch=prefetches("zx4217", 0),
            query=models.RrfQuery(rrf=models.Rrf()),
            limit=5,
            with_prefetch_scores=True,
        )
        by_id = {p.id: p for p in result.points}
        planted = self.docs[20]["id"]
        # Found by BM25 only: dense entry is None, not zero.
        self.assertIsNotNone(by_id[planted].prefetch[0])
        self.assertIsNone(by_id[planted].prefetch[1])
        self.assertAlmostEqual(by_id[planted].prefetch[0].score, 2.524, places=3)

    def test_text_query_without_scoring_index_fails(self):
        client = build_client(self.docs, scoring=False)
        with self.assertRaises(Exception) as ctx:
            search(client, "bm25", "zx4217", 0)
        self.assertIn("scoring", str(ctx.exception))

    def test_dbsf_weight_count_must_match_prefetches(self):
        with self.assertRaises(Exception):
            self.client.query_points(
                "docs",
                prefetch=prefetches("zx4217", 0),
                query=models.DbsfQuery(dbsf=models.Dbsf(weights=[1.0])),
                limit=5,
            )

    def test_empty_bm25_prefetch_still_fuses(self):
        # A paraphrase with no token overlap: BM25 returns nothing and
        # RRF falls back to the dense ranking instead of erroring.
        got = search(self.client, "rrf", "money back for a purchase", 0)
        dense = search(self.client, "dense", "money back for a purchase", 0)
        self.assertEqual(got, dense)


if __name__ == "__main__":
    unittest.main()
