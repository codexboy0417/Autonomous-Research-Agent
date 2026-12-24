import asyncio
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.exporters import export_bibtex, export_json_bundle, export_markdown_bundle, export_ris
from backend.llm_manager import SmartLLMManager
from backend.rag_engine import VaultPageIndex
from backend.research_agents import (
    DeepResearchPipeline,
    _deterministic_claims_for_doc,
    _deterministic_dead_ends,
    _verify_quote_against_page,
)
from backend.server import app
from backend.vault import ResearchVault


class DeepResearcherPipelineTests(unittest.TestCase):
    def test_quote_verification_anchors_or_snaps_truthfully(self):
        page_text = (
            "Experiments ran on MS MARCO with N = 12000 queries. "
            "Linear attention improved throughput by 3.2x at 16k tokens, "
            "though recall dropped 4.8% on exact lexical needle tests."
        )
        q1, exact1 = _verify_quote_against_page(page_text, "Linear attention improved throughput by 3.2x at 16k tokens")
        self.assertTrue(exact1)
        self.assertIn("3.2x", q1)

        q2, exact2 = _verify_quote_against_page(page_text, "Completely hallucinated unrelated sentence about Mars rovers.")
        self.assertFalse(exact2)
        self.assertNotIn("Mars rovers", q2)

    def test_vault_page_index_section_filtering_and_ollama_embeddings(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = ResearchVault(db_path=Path(tmp) / "v.db", artifacts_dir=Path(tmp) / "a")
            try:
                rid = vault.create_run("Linear Attention", "Linear Attention", depth_tier="standard")
                vault.upsert_sources(rid, [{
                    "doc_id": "DOC-LIN",
                    "title": "Linear Attention Study",
                    "authors": ["A. Researcher"],
                    "year": 2023,
                    "venue": "NeurIPS",
                    "source_provider": "arXiv",
                    "url": "https://arxiv.org/abs/2301.0001",
                    "prisma_status": "INCLUDED",
                }])
                vault.save_raw_pages(rid, "DOC-LIN", [
                    {
                        "page_num": 1,
                        "section_type": "methodology",
                        "heading": "Method",
                        "text": "Kernel projection approximates softmax dot products in linear O(N) time.",
                        "word_count": 11,
                    },
                    {
                        "page_num": 2,
                        "section_type": "limitations",
                        "heading": "Limitations",
                        "text": "Kernel approximation was abandoned for associative recall tasks because memory capacity saturated early.",
                        "word_count": 13,
                    },
                ])

                idx = VaultPageIndex()
                count = asyncio.run(idx.build_from_vault_async(vault, rid))
                self.assertEqual(count, 2)

                lim_hits = asyncio.run(idx.search_async("abandoned associative recall", section_types=["limitations"], top_k=5))
                self.assertEqual(len(lim_hits), 1)
                self.assertEqual(lim_hits[0]["page"]["page_num"], 2)

                # Verify Ollama embedding branch builds index cleanly with arbitrary dimension (e.g. 4-d mock)
                async def fake_embed(texts):
                    return [[0.5, 0.5, 0.5, 0.5] for _ in texts]

                with patch("backend.rag_engine.llm_manager.embed_texts", side_effect=fake_embed):
                    idx_ol = VaultPageIndex()
                    cnt_ol = asyncio.run(idx_ol.build_from_vault_async(vault, rid))
                    self.assertEqual(cnt_ol, 2)
                    self.assertTrue(idx_ol._use_ollama_emb)
                    self.assertEqual(idx_ol.dim, 4)
                    hits_ol = asyncio.run(idx_ol.search_async("kernel linear", top_k=2))
                    self.assertEqual(len(hits_ol), 2)
            finally:
                vault.close()

    def test_end_to_end_pipeline_exporters_and_multi_tab_vault_apis(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = ResearchVault(db_path=Path(tmp) / "pipe.db", artifacts_dir=Path(tmp) / "arts")
            pipeline = DeepResearchPipeline(vault=vault)

            async def fake_crawl(v, run_id, topic, query_variants=None, depth_tier="standard", on_progress=None):
                inc = [
                    {
                        "doc_id": "OAX-100",
                        "title": "Sparse Routing for Multi-Document Retrieval",
                        "authors": ["Jane Doe", "John Smith"],
                        "year": 2021,
                        "venue": "ACL",
                        "source_provider": "OpenAlex",
                        "source_type": "paper",
                        "url": "https://doi.org/10.1000/sparse",
                        "doi": "10.1000/sparse",
                        "citation_count": 140,
                        "abstract": "Sparse routing improves retrieval speed on HotpotQA by 2.4x.",
                        "prisma_status": "INCLUDED",
                        "integrity_status": "ACTIVE",
                    },
                    {
                        "doc_id": "GH-200",
                        "title": "open-rag/dense-router (4,200 stars, Python)",
                        "authors": ["open-rag"],
                        "year": 2024,
                        "venue": "GitHub (Python)",
                        "source_provider": "GitHub",
                        "source_type": "code_repo",
                        "url": "https://github.com/open-rag/dense-router",
                        "citation_count": 4200,
                        "abstract": "Reference implementation evaluated on MS MARCO with MRR = 0.42.",
                        "prisma_status": "INCLUDED",
                        "integrity_status": "ACTIVE",
                    },
                ]
                exc = [
                    {
                        "doc_id": "CR-RET",
                        "title": "Retracted Dense Hashing Benchmark",
                        "authors": ["R. Author"],
                        "year": 2022,
                        "venue": "Workshop",
                        "source_provider": "Crossref",
                        "url": "https://doi.org/10.1000/retracted",
                        "doi": "10.1000/retracted",
                        "prisma_status": "EXCLUDED_RETRACTED",
                        "exclusion_reason": "Retracted notice in Crossref.",
                        "integrity_status": "RETRACTED",
                        "retraction_notes": "Dataset leakage discovered post-publication.",
                    }
                ]
                v.upsert_sources(run_id, inc + exc)
                v.save_raw_pages(run_id, "OAX-100", [
                    {
                        "page_num": 1,
                        "section_type": "methodology",
                        "heading": "Methodology",
                        "text": "Our sparse router computes top-k bucket scores via L = sum(q_i * d_i) / Z.",
                        "word_count": 15,
                        "equations": ["L = sum(q_i * d_i) / Z"],
                    },
                    {
                        "page_num": 2,
                        "section_type": "results",
                        "heading": "Results",
                        "text": "Evaluated with N = 7405 queries on HotpotQA, achieving F1 = 78.4% and 2.4x speedup.",
                        "word_count": 16,
                    },
                    {
                        "page_num": 3,
                        "section_type": "limitations",
                        "heading": "Limitations & Failed Baselines",
                        "text": "Uniform hashing was abandoned in prior experiments because collision noise degraded accuracy by 19% at scale.",
                        "word_count": 17,
                    },
                    {
                        "page_num": 4,
                        "section_type": "future_work",
                        "heading": "Future Work",
                        "text": "Future work should test learned dynamic routing kernels across multilingual benchmarks.",
                        "word_count": 12,
                    },
                ])
                v.save_raw_pages(run_id, "GH-200", [
                    {
                        "page_num": 1,
                        "section_type": "code_readme",
                        "heading": "README",
                        "text": "Supports MS MARCO and BEIR evaluation achieving MRR 0.42 at 18 ms latency.",
                        "word_count": 14,
                    }
                ])
                prisma = {
                    "candidates_found": 5,
                    "duplicates_removed": 1,
                    "unique_screened": 4,
                    "retracted_quarantined": 1,
                    "excluded_off_topic": 1,
                    "included": 2,
                    "excluded_total": 3,
                    "snowball_discovered": 1,
                    "citation_edges": 2,
                }
                return {
                    "included_sources": inc,
                    "excluded_sources": exc,
                    "prisma": prisma,
                    "total_pages_indexed": 5,
                    "total_words_indexed": 74,
                    "citation_edges_count": 2,
                }

            try:
                with patch("backend.research_agents.crawl_and_ingest_topic", side_effect=fake_crawl), patch(
                    "backend.research_agents.llm_manager.has_active_engine", return_value=False
                ), patch("backend.sentiment_analyzer.llm_manager.has_active_engine", return_value=False):
                    payload = asyncio.run(pipeline.run("Sparse Routing Retrieval", depth_tier="exhaustive"))

                rid = payload["run_id"]
                self.assertEqual(payload["depth_tier"], "exhaustive")
                self.assertGreaterEqual(payload["total_pages_indexed"], 5)
                self.assertEqual(len(payload["dossier_sections"]), 17)
                self.assertTrue(any("78.4%" in (c.get("quantitative_metric") or "") or "F1" in (c.get("quantitative_metric") or "") for c in payload["claims_detailed"]))
                self.assertGreaterEqual(len(payload["dead_ends"]), 2)  # Retracted study + abandoned hashing path
                self.assertTrue(any(p["failure_category"] == "RETRACTED_OR_INVALID" for p in payload["dead_ends"]))
                self.assertTrue(any("https://github.com/open-rag/dense-router" == m.get("code_url") for m in payload["methods_benchmarks"]))
                self.assertGreaterEqual(len(payload["gaps"]), 1)

                # Exporters check
                bib = export_bibtex(vault, rid)
                self.assertIn("@article{", bib)
                self.assertIn("10.1000/sparse", bib)
                ris = export_ris(vault, rid)
                self.assertIn("TY  - JOUR", ris)
                self.assertIn("ER  -", ris)
                md = export_markdown_bundle(vault, rid)
                self.assertIn("Kyu Chhodi Hai", md)
                js = json.loads(export_json_bundle(vault, rid))
                self.assertEqual(js["overview"]["run_id"], rid)

                # Verify REST endpoints return 200 and full structured data
                with patch("backend.server.get_vault", return_value=vault):
                    client = TestClient(app)
                    self.assertEqual(client.get("/api/runs").status_code, 200)
                    r_raw = client.get(f"/api/runs/{rid}/raw-vault?section_type=limitations")
                    self.assertEqual(r_raw.status_code, 200)
                    self.assertEqual(r_raw.json()["total_pages_matching"], 1)

                    r_dead = client.get(f"/api/runs/{rid}/dead-ends")
                    self.assertGreaterEqual(len(r_dead.json()["dead_ends"]), 2)

                    r_lin = client.get(f"/api/runs/{rid}/lineage")
                    lin_json = r_lin.json()
                    self.assertEqual(lin_json["top_authors"][0]["author"], "Jane Doe")
                    self.assertGreaterEqual(len(lin_json["eras"]), 1)

                    r_clm = client.get(f"/api/runs/{rid}/claims")
                    self.assertGreaterEqual(r_clm.json()["total"], 1)

                    r_bib = client.get(f"/api/runs/{rid}/export?format=bibtex")
                    self.assertEqual(r_bib.status_code, 200)
                    self.assertIn("Sparse Routing for Multi-Document Retrieval", r_bib.text)
            finally:
                vault.close()

    def test_llm_manager_ollama_embeddings_and_map_reduce_routing(self):
        mgr = SmartLLMManager()
        mgr.ollama_enabled = True
        mgr.ollama_state["daemon_online"] = True
        mgr.ollama_state["embedding_models"] = ["nomic-embed-text:latest"]
        mgr.providers["ollama"].authenticated = True
        mgr.providers["ollama"].enabled = True
        mgr.providers["ollama"].selected_model = "qwen2.5:7b"
        mgr.ollama_state["primary_model"] = "qwen2.5:7b"
        mgr.ollama_state["fast_model"] = "llama3.2:3b"

        mgr.providers["google"].authenticated = True
        mgr.providers["google"].enabled = True
        mgr.providers["google"].selected_model = "gemini-3-flash-preview"

        self.assertEqual(mgr._choose_ollama_model_for_task("map_extraction"), "llama3.2:3b")
        self.assertEqual(mgr._choose_ollama_model_for_task("reduce_synthesis"), "qwen2.5:7b")

        async def fake_embed_http(method, url, headers=None, json_body=None, timeout=30.0):
            return 200, {"embeddings": [[0.1, 0.2, 0.3] for _ in json_body["input"]]}, ""

        with patch("backend.llm_manager._http_request", side_effect=fake_embed_http):
            vecs = asyncio.run(mgr.embed_texts(["chunk one", "chunk two"]))
            self.assertEqual(vecs, [[0.1, 0.2, 0.3], [0.1, 0.2, 0.3]])

    def test_deterministic_noise_filters_and_lineage_era_fallback(self):
        src = {"doc_id": "OAX-NOISE", "title": "Survey on Memory", "url": "https://example.org/survey"}
        pages = [{
            "page_num": 3,
            "section_type": "body",
            "heading": "Examples",
            "raw_text": (
                "Instruction: Solve 2x + 3 = 11 for x. "
                "Retrieved context: Hennessey Venom GT accelerates in 32 seconds at top test speed. "
                "2.1 LLM-based Agent Systems introduce tool calling pipelines. "
                "Working Memory Section 4.3 covers short-term buffers... Section 4.4 reviews episodic storage. "
                "Empirically, sparse gating achieves 81.2% F1 across N = 4500 multi-hop queries while reducing latency by 2.4x."
            ),
        }]
        claims = _deterministic_claims_for_doc(src, pages)
        self.assertEqual(len(claims), 1)
        self.assertIn("81.2% F1", claims[0]["claim_text"])
        self.assertNotIn("2x + 3", claims[0]["claim_text"])
        self.assertNotIn("Venom GT", claims[0]["claim_text"])
        self.assertNotIn("2.1 LLM-based", claims[0]["claim_text"])

        dead_hits = [{
            "page": {
                "doc_id": "OAX-NOISE",
                "page_num": 5,
                "section_type": "limitations",
                "heading": "Limitations",
                "title": "Survey on Memory",
                "year": 2023,
                "raw_text": (
                    "Our framework introduces hierarchical gating to mitigate prior retrieval failures. "
                    "We propose a novel cache to overcome quadratic attention collapse in long contexts. "
                    "Fixed k-NN flat FAISS indexing fails to scale beyond 50M passages due to severe memory bandwidth bottlenecks."
                ),
            }
        }]
        dead_ends = _deterministic_dead_ends(dead_hits, [])
        self.assertEqual(len(dead_ends), 1)
        self.assertIn("FAISS indexing fails to scale", dead_ends[0]["why_abandoned"])
        self.assertNotIn("Our framework introduces", dead_ends[0]["why_abandoned"])
        self.assertNotIn("We propose a novel", dead_ends[0]["why_abandoned"])

        with tempfile.TemporaryDirectory() as tmp:
            vault = ResearchVault(db_path=Path(tmp) / "lin.db", artifacts_dir=Path(tmp) / "arts")
            try:
                pipeline = DeepResearchPipeline(vault=vault)
                timeline = [
                    {"year": "2019", "works": [{"doc_id": "D1", "title": "Dense DPR", "citation_count": 400, "authors": ["A. One"]}]},
                    {"year": "2021", "works": [{"doc_id": "D2", "title": "REALM & RAG", "citation_count": 1200, "authors": ["B. Two"]}]},
                    {"year": "2024", "works": [{"doc_id": "D3", "title": "Self-RAG", "citation_count": 310, "authors": ["C. Three"]}]},
                ]
                with patch("backend.research_agents.llm_manager.has_active_engine", return_value=False):
                    lin = asyncio.run(pipeline.build_lineage_narrative("run_x", "RAG", {"timeline": timeline}))
                self.assertGreaterEqual(len(lin["eras"]), 3)
                self.assertIn("2019", lin["trajectory_verdict"])
                self.assertIn("D2", lin["trajectory_verdict"])
            finally:
                vault.close()


if __name__ == "__main__":
    unittest.main()
