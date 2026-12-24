import tempfile
import unittest
from pathlib import Path

from backend.crawler import _reconstruct_openalex_abstract, deduplicate_and_screen
from backend.parser import parse_html_document, parse_jats_xml, parse_markdown_or_text, parse_pdf_bytes
from backend.vault import ResearchVault


class VaultCrawlerParserTests(unittest.TestCase):
    def test_pdf_parser_extracts_pages_and_classifies_sections(self):
        import pymupdf as fitz

        doc = fitz.open()
        p1 = doc.new_page()
        p1.insert_text((50, 72), "Abstract\nWe evaluate retrieval-augmented generation accuracy across benchmarks.")
        p2 = doc.new_page()
        p2.insert_text((50, 72), "3. Methodology\nWe propose equation loss = sum(y_i) / N using dense vectors.")
        p3 = doc.new_page()
        p3.insert_text((50, 72), "6. Limitations and Future Work\nPrior single-pass heuristics failed due to high variance.")
        pdf_bytes = doc.tobytes()
        doc.close()

        parsed = parse_pdf_bytes(pdf_bytes, max_pages=10)
        self.assertEqual(parsed.page_count, 3)
        self.assertEqual(parsed.pages[0].section_type, "abstract")
        self.assertEqual(parsed.pages[1].section_type, "methodology")
        self.assertIn(parsed.pages[2].section_type, ("limitations", "future_work"))
        self.assertIn("retrieval-augmented", parsed.raw_full_text)

    def test_jats_xml_and_html_parsing(self):
        xml_sample = """
        <article>
          <front><article-meta><abstract><p>Abstract testing transformer scaling laws.</p></abstract></article-meta></front>
          <body>
            <sec><title>Methodology</title><p>We train a 12-layer encoder with AdamW on 10B tokens.</p></sec>
            <sec><title>Limitations</title><p>Memory bandwidth limits batch scaling beyond 4096.</p></sec>
          </body>
        </article>
        """
        xml_doc = parse_jats_xml(xml_sample)
        sec_types = {p.section_type for p in xml_doc.pages}
        self.assertIn("abstract", sec_types)
        self.assertIn("methodology", sec_types)
        self.assertIn("limitations", sec_types)

        html_sample = """
        <html><body>
          <nav>Home | About</nav>
          <article>
            <h1>Postmortem: Why Approach X Failed</h1>
            <p>Approach X was abandoned in 2023 due to quadratic O(n^2) memory growth on production workloads.</p>
            <table><tr><th>Model</th><th>F1</th></tr><tr><td>Baseline</td><td>0.74</td></tr></table>
          </article>
        </body></html>
        """
        html_doc = parse_html_document(html_sample)
        self.assertGreaterEqual(html_doc.page_count, 1)
        self.assertIn("abandoned in 2023", html_doc.raw_full_text)
        self.assertNotIn("Home | About", html_doc.raw_full_text)
        self.assertTrue(html_doc.extracted_tables)

    def test_vault_persistence_queries_and_checkpoints(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = ResearchVault(
                db_path=Path(tmp) / "test_vault.db",
                artifacts_dir=Path(tmp) / "artifacts",
            )
            try:
                run_id = vault.create_run(
                    raw_query="Something about Transformer Efficiency",
                    clean_topic="Transformer Efficiency",
                    depth_tier="standard",
                    sentiment={"sentiment_label": "Exploratory Curiosity"},
                )
                vault.upsert_sources(run_id, [
                    {
                        "doc_id": "DOC-1",
                        "title": "Linear Attention Survey",
                        "authors": ["Alice Smith", "Bob Jones"],
                        "year": 2020,
                        "venue": "ICML",
                        "source_provider": "OpenAlex",
                        "url": "https://doi.org/10.1000/a",
                        "citation_count": 320,
                        "prisma_status": "INCLUDED",
                    },
                    {
                        "doc_id": "DOC-2",
                        "title": "Retracted Study",
                        "authors": ["Mallory"],
                        "year": 2021,
                        "prisma_status": "EXCLUDED_RETRACTED",
                        "exclusion_reason": "Retracted in Crossref",
                    },
                ])
                vault.save_raw_pages(run_id, "DOC-1", [
                    {
                        "page_num": 1,
                        "section_type": "methodology",
                        "heading": "3. Method",
                        "text": "Kernelized softmax replaces NxN matrix multiply.",
                        "word_count": 7,
                    },
                    {
                        "page_num": 2,
                        "section_type": "limitations",
                        "heading": "6. Limitations",
                        "text": "Performer random features underperform standard softmax on retrieval.",
                        "word_count": 9,
                    },
                ])
                vault.save_abandoned_paths(run_id, [
                    {
                        "path_id": "PATH-01",
                        "approach_name": "Uniform Random Feature Attention",
                        "active_era": "2020-2022",
                        "why_abandoned": "Degrades exact recall on associative key-value lookup.",
                        "failure_category": "EXPRESSIVITY_WALL",
                        "supporting_doc_ids": ["DOC-1"],
                        "evidence_quotes": ["Performer random features underperform standard softmax"],
                        "revival_potential": "MODERATE",
                    }
                ])
                vault.save_claims(run_id, [
                    {
                        "claim_id": "CLM-001",
                        "doc_id": "DOC-1",
                        "page_num": 1,
                        "section_type": "methodology",
                        "claim_text": "Kernelized softmax removes quadratic attention bottleneck.",
                        "quantitative_metric": "O(N) complexity",
                        "verbatim_quote": "Kernelized softmax replaces NxN matrix multiply.",
                        "entailment_verdict": "SUPPORTED",
                        "sha256": "abc123",
                    }
                ])
                vault.save_checkpoint(run_id, "map:DOC-1", "DOC-1", "claims", {"done": True})
                vault.update_run_progress(run_id, status="completed", progress_stage="done", completed=True)

                ov = vault.get_run_overview(run_id)
                self.assertEqual(ov["total_pages_indexed"], 2)
                self.assertEqual(ov["section_page_counts"]["limitations"], 1)

                raw = vault.query_raw_vault(run_id, section_type="limitations")
                self.assertEqual(raw["total_pages_matching"], 1)
                self.assertEqual(len(vault.get_dead_ends(run_id)), 1)
                self.assertEqual(vault.query_claims(run_id)["total"], 1)
                self.assertEqual(vault.get_lineage(run_id)["top_authors"][0]["author"], "Alice Smith")
                self.assertEqual(vault.get_checkpoint(run_id, "map:DOC-1")["done"], True)
            finally:
                vault.close()

    def test_prisma_screening_and_openalex_abstract_reconstruction(self):
        abs_text = _reconstruct_openalex_abstract({"Neural": [0], "networks": [1], "scale.": [2]})
        self.assertEqual(abs_text, "Neural networks scale.")

        candidates = [
            {
                "doc_id": "A1",
                "title": "Sparse Attention for Long Context",
                "doi": "10.1000/1",
                "pdf_url": "https://arxiv.org/pdf/2401.0001.pdf",
                "abstract": "Sparse attention improves long context memory.",
                "citation_count": 40,
                "integrity_status": "ACTIVE",
            },
            {
                "doc_id": "A2",
                "title": "Sparse Attention for Long Context",
                "doi": "10.1000/1",
                "pdf_url": "",
                "abstract": "dup",
                "citation_count": 10,
                "integrity_status": "ACTIVE",
            },
            {
                "doc_id": "A3",
                "title": "Retracted Attention Claims",
                "doi": "10.1000/ret",
                "abstract": "Sparse attention retracted work.",
                "integrity_status": "RETRACTED",
                "retraction_notes": "Fabricated benchmarks",
            },
            {
                "doc_id": "A4",
                "title": "Ancient Roman Pottery Glazes",
                "doi": "10.1000/pottery",
                "abstract": "Archaeological kiln findings in Tuscany.",
                "integrity_status": "ACTIVE",
            },
        ]
        inc, exc, prisma = deduplicate_and_screen(candidates, "Sparse Attention Long Context")
        self.assertEqual(prisma["duplicates_removed"], 1)
        self.assertEqual(prisma["retracted_quarantined"], 1)
        self.assertEqual(prisma["excluded_off_topic"], 1)
        self.assertEqual([s["doc_id"] for s in inc], ["A1"])


if __name__ == "__main__":
    unittest.main()
