import unittest

from backend.rag_engine import rag_store
from backend.agents import build_17_part_academic_dossier


class AgentAndReproducibilityTests(unittest.TestCase):
    def test_dynamic_reproducibility_scoring_varies_with_artifacts(self):
        high_doc = {
            "doc_id": "TEST-GH-01",
            "title": "Distributed Graph Benchmark Suite on GitHub",
            "platform": "GitHub Open Source",
            "url": "https://github.com/example/repo",
            "text": "Includes benchmark dataset splits, PyTorch Docker requirements, algorithm hyperparameters, and GPU latency profiling.",
        }
        minimal_doc = {
            "doc_id": "TEST-MIN-02",
            "title": "Short Position Essay",
            "platform": "Commentary",
            "url": "https://example.org/essay",
            "text": "Brief commentary without code links or compute benchmarks.",
        }
        high_res = rag_store.inspect_reproducibility("TEST-GH-01", chunk=high_doc)
        min_res = rag_store.inspect_reproducibility("TEST-MIN-02", chunk=minimal_doc)
        self.assertGreater(high_res["total_score"], min_res["total_score"])

    def test_17_part_dossier_structure(self):
        sample_acad = [
            {
                "rrf_score": 0.031,
                "keyword_overlap": 0.8,
                "chunk": {
                    "doc_id": "OA-1234",
                    "title": "Empirical Studies on Machine Learning Generalization",
                    "authors": "A. Researcher",
                    "platform": "OpenAlex",
                    "doi": "10.1000/ml.example",
                    "url": "https://openalex.org/W1234",
                    "text": "Generalization error depends on training distribution coverage.",
                },
            }
        ]
        sample_mkt = [
            {
                "rrf_score": 0.025,
                "keyword_overlap": 0.7,
                "chunk": {
                    "doc_id": "LOCAL-01",
                    "title": "Local Unlinked Corpus Note",
                    "authors": "Lab Notes",
                    "platform": "Custom Upload",
                    "doi": "",
                    "url": "",
                    "text": "Internal benchmark note without external URL.",
                },
            }
        ]
        full_md, sections = build_17_part_academic_dossier(
            topic="Machine Learning Generalization",
            acad_evidence=sample_acad,
            mkt_evidence=sample_mkt,
            gaps=[],
            integrity_cards=[],
            audit_verdict={},
            reproducibility_cards=[],
            contradictions=[],
            claims=[],
        )
        self.assertEqual(len(sections), 17)
        self.assertIn("Machine Learning Generalization", full_md)
        self.assertIn("[View Primary Source](https://openalex.org/W1234)", full_md)
        self.assertNotIn("NVLink", full_md)
        self.assertNotIn("Dr. Alex Mercer", full_md)
        self.assertNotIn("https://doi.org/)", full_md)
        self.assertNotIn("(https://arxiv.org)", full_md)


if __name__ == "__main__":
    unittest.main()
