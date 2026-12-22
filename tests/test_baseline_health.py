import unittest
from fastapi.testclient import TestClient

from backend.server import app
from backend.rag_engine import ResearchIntelligenceStore, rag_store


class BaselineHealthTests(unittest.TestCase):
    def test_index_and_agents_endpoints(self):
        with TestClient(app) as client:
            res_home = client.get("/")
            self.assertEqual(res_home.status_code, 200)
            self.assertIn("Munder Difflin", res_home.text)

            res_agents = client.get("/api/agents")
            self.assertEqual(res_agents.status_code, 200)
            agents = res_agents.json().get("agents", [])
            self.assertGreaterEqual(len(agents), 6)

    def test_hybrid_collection_dedup(self):
        papers = [
            {"title": "Sparse Graph Attention for Multi-Agent Systems", "doi": "10.1000/a"},
            {"title": "Sparse Graph Attention for Multi Agent Systems", "doi": ""},
            {"title": "Quantum Variational Eigensolver Noise Mitigation", "doi": "10.1000/b"},
        ]
        unique, removed = rag_store.deduplicate(papers)
        self.assertEqual(len(unique), 2)
        self.assertEqual(removed, 1)

    def test_query_scope_isolation_and_zero_synthetic_dois(self):
        store = ResearchIntelligenceStore()
        acad = store.get_collection("academic_papers")
        acad.add_document(
            doc_id="SEARCH-SOLAR",
            title="Old Solar Energy Paper",
            content="Solar photovoltaic inverter efficiency study.",
            url="https://example.org/solar",
            doi="",
            is_custom=False,
        )
        store.custom_doc_ids.add("CUST-USER")
        acad.add_document(
            doc_id="CUST-USER",
            title="User Uploaded Corpus",
            content="Custom uploaded research PDF text.",
            url="",
            doi="",
            is_custom=True,
        )

        # Verify empty DOI stays empty (never fabricated 10.1145/...)
        for ch in acad.chunks:
            self.assertEqual(ch.doi, "")
            self.assertNotIn("10.1145/", ch.doi)

        claims = store.build_claim_graph(
            "Solar Energy",
            [{"chunk": acad.chunks[0].to_dict(), "rrf_score": 0.02, "keyword_overlap": 0.8}],
        )
        self.assertEqual(claims[0]["evidence"]["doi"], "")
        self.assertEqual(claims[0]["evidence"]["url"], "https://example.org/solar")

        # Resetting per-query scope removes transient search docs while preserving custom uploads
        store.reset_query_scope()
        remaining_ids = [c.doc_id for c in acad.chunks]
        self.assertNotIn("SEARCH-SOLAR", remaining_ids)
        self.assertIn("CUST-USER", remaining_ids)


if __name__ == "__main__":
    unittest.main()
