"""
Persistent Raw Research Vault (SQLite + Local Artifact Store)
Stores full-text pages, citation graphs, PRISMA screening records, claims/entailments,
abandoned paths ("kyu chhodi"), methods/benchmarks, contradictions, gaps, and checkpoints.
"""
import hashlib
import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from backend.paths import get_app_data_dir
except ImportError:
    from paths import get_app_data_dir


DEPTH_PRESETS: Dict[str, Dict[str, int]] = {
    "fast": {"page_budget": 60, "max_included_sources": 22, "snowball_seeds": 3, "max_pages_per_pdf": 18},
    "standard": {"page_budget": 280, "max_included_sources": 48, "snowball_seeds": 6, "max_pages_per_pdf": 35},
    "exhaustive": {"page_budget": 1100, "max_included_sources": 110, "snowball_seeds": 10, "max_pages_per_pdf": 55},
}


class ResearchVault:
    """Thread-safe persistent SQLite store + artifact cache for deep research runs."""

    def __init__(self, db_path: Optional[Path] = None, artifacts_dir: Optional[Path] = None):
        app_dir = get_app_data_dir()
        self.db_path = Path(db_path) if db_path else (app_dir / "research_vault.db")
        self.artifacts_dir = Path(artifacts_dir) if artifacts_dir else (app_dir / "vault_artifacts")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._init_schema()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS research_runs (
                run_id TEXT PRIMARY KEY,
                raw_query TEXT NOT NULL,
                clean_topic TEXT NOT NULL,
                depth_tier TEXT DEFAULT 'standard',
                page_budget INTEGER DEFAULT 280,
                total_pages_indexed INTEGER DEFAULT 0,
                total_words_indexed INTEGER DEFAULT 0,
                total_sources_found INTEGER DEFAULT 0,
                total_sources_included INTEGER DEFAULT 0,
                total_sources_excluded INTEGER DEFAULT 0,
                status TEXT DEFAULT 'running',
                progress_stage TEXT DEFAULT 'initializing',
                sentiment_json TEXT DEFAULT '{}',
                plan_json TEXT DEFAULT '{}',
                prisma_json TEXT DEFAULT '{}',
                telemetry_json TEXT DEFAULT '{}',
                created_at REAL NOT NULL,
                completed_at REAL,
                error_text TEXT DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS sources (
                run_id TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                title TEXT NOT NULL,
                authors_json TEXT DEFAULT '[]',
                year INTEGER,
                venue TEXT DEFAULT '',
                source_provider TEXT DEFAULT '',
                source_type TEXT DEFAULT 'paper',
                url TEXT DEFAULT '',
                pdf_url TEXT DEFAULT '',
                local_artifact_path TEXT DEFAULT '',
                doi TEXT DEFAULT '',
                arxiv_id TEXT DEFAULT '',
                citation_count INTEGER DEFAULT 0,
                influential_citation_count INTEGER DEFAULT 0,
                page_count INTEGER DEFAULT 0,
                word_count INTEGER DEFAULT 0,
                relevance_score REAL DEFAULT 0.0,
                abstract TEXT DEFAULT '',
                prisma_status TEXT DEFAULT 'INCLUDED',
                exclusion_reason TEXT DEFAULT '',
                integrity_status TEXT DEFAULT 'ACTIVE',
                retraction_notes TEXT DEFAULT '',
                reproducibility_score INTEGER DEFAULT 0,
                reproducibility_json TEXT DEFAULT '{}',
                raw_metadata_json TEXT DEFAULT '{}',
                PRIMARY KEY (run_id, doc_id)
            );
            CREATE INDEX IF NOT EXISTS idx_sources_run_status ON sources(run_id, prisma_status);

            CREATE TABLE IF NOT EXISTS raw_pages (
                page_id TEXT PRIMARY KEY,
                run_id TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                page_num INTEGER NOT NULL,
                section_type TEXT DEFAULT 'body',
                heading TEXT DEFAULT '',
                raw_text TEXT NOT NULL,
                word_count INTEGER DEFAULT 0,
                tables_json TEXT DEFAULT '[]',
                equations_json TEXT DEFAULT '[]',
                sha256 TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_raw_pages_run_doc ON raw_pages(run_id, doc_id, page_num);
            CREATE INDEX IF NOT EXISTS idx_raw_pages_run_sec ON raw_pages(run_id, section_type);

            CREATE TABLE IF NOT EXISTS citation_edges (
                run_id TEXT NOT NULL,
                source_doc_id TEXT NOT NULL,
                target_key TEXT NOT NULL,
                target_title TEXT DEFAULT '',
                target_doi TEXT DEFAULT '',
                target_url TEXT DEFAULT '',
                target_year INTEGER,
                relation_type TEXT NOT NULL,
                PRIMARY KEY (run_id, source_doc_id, target_key, relation_type)
            );

            CREATE TABLE IF NOT EXISTS claims (
                run_id TEXT NOT NULL,
                claim_id TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                page_num INTEGER DEFAULT 1,
                section_type TEXT DEFAULT 'results',
                claim_text TEXT NOT NULL,
                quantitative_metric TEXT DEFAULT '',
                sample_size TEXT DEFAULT '',
                condition_context TEXT DEFAULT '',
                verbatim_quote TEXT NOT NULL,
                entailment_verdict TEXT DEFAULT 'SUPPORTED',
                entailment_confidence REAL DEFAULT 0.75,
                source_url TEXT DEFAULT '',
                sha256 TEXT NOT NULL,
                PRIMARY KEY (run_id, claim_id)
            );

            CREATE TABLE IF NOT EXISTS abandoned_paths (
                run_id TEXT NOT NULL,
                path_id TEXT NOT NULL,
                approach_name TEXT NOT NULL,
                active_era TEXT DEFAULT '',
                why_abandoned TEXT NOT NULL,
                failure_category TEXT DEFAULT 'METHOD_LIMITATION',
                blocking_factors TEXT DEFAULT '',
                supporting_doc_ids_json TEXT DEFAULT '[]',
                evidence_quotes_json TEXT DEFAULT '[]',
                revival_potential TEXT DEFAULT 'LOW',
                revival_reason TEXT DEFAULT '',
                PRIMARY KEY (run_id, path_id)
            );

            CREATE TABLE IF NOT EXISTS methods_benchmarks (
                run_id TEXT NOT NULL,
                entry_id TEXT NOT NULL,
                doc_id TEXT NOT NULL,
                algorithm_name TEXT NOT NULL,
                how_it_works TEXT DEFAULT '',
                key_equations_json TEXT DEFAULT '[]',
                datasets_json TEXT DEFAULT '[]',
                metrics_json TEXT DEFAULT '[]',
                baseline_results_json TEXT DEFAULT '[]',
                compute_budget TEXT DEFAULT '',
                code_url TEXT DEFAULT '',
                limitations_text TEXT DEFAULT '',
                future_work_text TEXT DEFAULT '',
                PRIMARY KEY (run_id, entry_id)
            );

            CREATE TABLE IF NOT EXISTS contradictions (
                run_id TEXT NOT NULL,
                contradiction_id TEXT NOT NULL,
                topic_axis TEXT NOT NULL,
                consensus_status TEXT DEFAULT 'MIXED_EVIDENCE',
                position_a_summary TEXT DEFAULT '',
                position_b_summary TEXT DEFAULT '',
                divergence_reason TEXT DEFAULT '',
                supporting_docs_a_json TEXT DEFAULT '[]',
                supporting_docs_b_json TEXT DEFAULT '[]',
                resolution_notes TEXT DEFAULT '',
                PRIMARY KEY (run_id, contradiction_id)
            );

            CREATE TABLE IF NOT EXISTS research_gaps (
                run_id TEXT NOT NULL,
                gap_id TEXT NOT NULL,
                title TEXT NOT NULL,
                category TEXT DEFAULT 'METHOD_GAP',
                priority_score INTEGER DEFAULT 75,
                evidence_scarcity TEXT DEFAULT 'Moderate',
                description TEXT NOT NULL,
                suggested_hypothesis TEXT DEFAULT '',
                validation_experiment TEXT DEFAULT '',
                novelty_risk TEXT DEFAULT '',
                supporting_doc_ids_json TEXT DEFAULT '[]',
                PRIMARY KEY (run_id, gap_id)
            );

            CREATE TABLE IF NOT EXISTS synthesis_reports (
                run_id TEXT NOT NULL,
                section_id TEXT NOT NULL,
                part_num INTEGER NOT NULL,
                title TEXT NOT NULL,
                markdown TEXT NOT NULL,
                PRIMARY KEY (run_id, section_id)
            );

            CREATE TABLE IF NOT EXISTS map_checkpoints (
                run_id TEXT NOT NULL,
                checkpoint_key TEXT NOT NULL,
                doc_id TEXT DEFAULT '',
                stage_name TEXT DEFAULT '',
                payload_json TEXT NOT NULL,
                updated_at REAL NOT NULL,
                PRIMARY KEY (run_id, checkpoint_key)
            );
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def run_artifact_dir(self, run_id: str) -> Path:
        p = self.artifacts_dir / run_id
        p.mkdir(parents=True, exist_ok=True)
        return p

    def save_binary_artifact(self, run_id: str, doc_id: str, ext: str, data: bytes) -> str:
        safe_id = "".join(c if c.isalnum() or c in "-_." else "_" for c in doc_id)[:80]
        target = self.run_artifact_dir(run_id) / f"{safe_id}.{ext.lstrip('.')}"
        target.write_bytes(data)
        return str(target)

    def create_run(
        self,
        raw_query: str,
        clean_topic: str,
        depth_tier: str = "standard",
        sentiment: Optional[Dict[str, Any]] = None,
        run_id: Optional[str] = None,
    ) -> str:
        rid = run_id or f"run_{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}"
        preset = DEPTH_PRESETS.get(depth_tier, DEPTH_PRESETS["standard"])
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO research_runs (
                    run_id, raw_query, clean_topic, depth_tier, page_budget,
                    status, progress_stage, sentiment_json, created_at
                ) VALUES (?, ?, ?, ?, ?, 'running', 'queued', ?, ?)
                """,
                (
                    rid,
                    raw_query,
                    clean_topic,
                    depth_tier if depth_tier in DEPTH_PRESETS else "standard",
                    preset["page_budget"],
                    json.dumps(sentiment or {}, ensure_ascii=False),
                    time.time(),
                ),
            )
            self._conn.commit()
        return rid

    def update_run_progress(
        self,
        run_id: str,
        status: Optional[str] = None,
        progress_stage: Optional[str] = None,
        plan: Optional[Dict[str, Any]] = None,
        prisma: Optional[Dict[str, Any]] = None,
        telemetry: Optional[Dict[str, Any]] = None,
        error_text: Optional[str] = None,
        completed: bool = False,
    ) -> None:
        fields: List[str] = []
        vals: List[Any] = []
        if status is not None:
            fields.append("status = ?")
            vals.append(status)
        if progress_stage is not None:
            fields.append("progress_stage = ?")
            vals.append(progress_stage)
        if plan is not None:
            fields.append("plan_json = ?")
            vals.append(json.dumps(plan, ensure_ascii=False))
        if prisma is not None:
            fields.append("prisma_json = ?")
            vals.append(json.dumps(prisma, ensure_ascii=False))
            fields.extend([
                "total_sources_found = ?",
                "total_sources_included = ?",
                "total_sources_excluded = ?",
            ])
            vals.extend([
                int(prisma.get("candidates_found", 0)),
                int(prisma.get("included", 0)),
                int(prisma.get("excluded_total", 0)),
            ])
        if telemetry is not None:
            fields.append("telemetry_json = ?")
            vals.append(json.dumps(telemetry, ensure_ascii=False))
        if error_text is not None:
            fields.append("error_text = ?")
            vals.append(error_text)
        if completed:
            fields.append("completed_at = ?")
            vals.append(time.time())

        if not fields:
            return

        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(word_count), 0) AS w, COUNT(*) AS p FROM raw_pages WHERE run_id = ?",
                (run_id,),
            ).fetchone()
            fields.extend(["total_pages_indexed = ?", "total_words_indexed = ?"])
            vals.extend([int(row["p"] or 0), int(row["w"] or 0)])
            vals.append(run_id)
            self._conn.execute(
                f"UPDATE research_runs SET {', '.join(fields)} WHERE run_id = ?",
                vals,
            )
            self._conn.commit()

    def upsert_sources(self, run_id: str, sources: List[Dict[str, Any]]) -> None:
        if not sources:
            return
        with self._lock:
            for s in sources:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO sources (
                        run_id, doc_id, title, authors_json, year, venue,
                        source_provider, source_type, url, pdf_url, local_artifact_path,
                        doi, arxiv_id, citation_count, influential_citation_count,
                        page_count, word_count, relevance_score, abstract,
                        prisma_status, exclusion_reason, integrity_status, retraction_notes,
                        reproducibility_score, reproducibility_json, raw_metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        s["doc_id"],
                        s.get("title", "Untitled"),
                        json.dumps(s.get("authors", []), ensure_ascii=False),
                        s.get("year"),
                        s.get("venue", ""),
                        s.get("source_provider", ""),
                        s.get("source_type", "paper"),
                        s.get("url", ""),
                        s.get("pdf_url", ""),
                        s.get("local_artifact_path", ""),
                        s.get("doi", ""),
                        s.get("arxiv_id", ""),
                        int(s.get("citation_count") or 0),
                        int(s.get("influential_citation_count") or 0),
                        int(s.get("page_count") or 0),
                        int(s.get("word_count") or 0),
                        float(s.get("relevance_score") or 0.0),
                        s.get("abstract", ""),
                        s.get("prisma_status", "INCLUDED"),
                        s.get("exclusion_reason", ""),
                        s.get("integrity_status", "ACTIVE"),
                        s.get("retraction_notes", ""),
                        int(s.get("reproducibility_score") or 0),
                        json.dumps(s.get("reproducibility", {}), ensure_ascii=False),
                        json.dumps(s.get("raw_metadata", {}), ensure_ascii=False),
                    ),
                )
            self._conn.commit()

    def save_raw_pages(self, run_id: str, doc_id: str, pages: List[Dict[str, Any]]) -> None:
        if not pages:
            return
        with self._lock:
            total_words = 0
            for p in pages:
                pnum = int(p.get("page_num", 1))
                text = p.get("text", "")
                wc = int(p.get("word_count") or len(text.split()))
                total_words += wc
                sha = p.get("sha256") or hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
                page_id = f"{run_id}:{doc_id}:p{pnum}"
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO raw_pages (
                        page_id, run_id, doc_id, page_num, section_type, heading,
                        raw_text, word_count, tables_json, equations_json, sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        page_id,
                        run_id,
                        doc_id,
                        pnum,
                        p.get("section_type", "body"),
                        p.get("heading", ""),
                        text,
                        wc,
                        json.dumps(p.get("tables", []), ensure_ascii=False),
                        json.dumps(p.get("equations", []), ensure_ascii=False),
                        sha,
                    ),
                )
            self._conn.execute(
                "UPDATE sources SET page_count = ?, word_count = ? WHERE run_id = ? AND doc_id = ?",
                (len(pages), total_words, run_id, doc_id),
            )
            self._conn.commit()

    def save_citation_edges(self, run_id: str, edges: List[Dict[str, Any]]) -> None:
        if not edges:
            return
        with self._lock:
            for e in edges:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO citation_edges (
                        run_id, source_doc_id, target_key, target_title,
                        target_doi, target_url, target_year, relation_type
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        e["source_doc_id"],
                        e["target_key"],
                        e.get("target_title", ""),
                        e.get("target_doi", ""),
                        e.get("target_url", ""),
                        e.get("target_year"),
                        e.get("relation_type", "backward_ref"),
                    ),
                )
            self._conn.commit()

    def save_claims(self, run_id: str, claims: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM claims WHERE run_id = ?", (run_id,))
            for c in claims:
                self._conn.execute(
                    """
                    INSERT INTO claims (
                        run_id, claim_id, doc_id, page_num, section_type, claim_text,
                        quantitative_metric, sample_size, condition_context,
                        verbatim_quote, entailment_verdict, entailment_confidence,
                        source_url, sha256
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        c["claim_id"],
                        c["doc_id"],
                        int(c.get("page_num") or 1),
                        c.get("section_type", "results"),
                        c["claim_text"],
                        c.get("quantitative_metric", ""),
                        c.get("sample_size", ""),
                        c.get("condition_context", ""),
                        c.get("verbatim_quote", ""),
                        c.get("entailment_verdict", "SUPPORTED"),
                        float(c.get("entailment_confidence") or 0.75),
                        c.get("source_url", ""),
                        c.get("sha256", ""),
                    ),
                )
            self._conn.commit()

    def save_abandoned_paths(self, run_id: str, paths: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM abandoned_paths WHERE run_id = ?", (run_id,))
            for p in paths:
                self._conn.execute(
                    """
                    INSERT INTO abandoned_paths (
                        run_id, path_id, approach_name, active_era, why_abandoned,
                        failure_category, blocking_factors, supporting_doc_ids_json,
                        evidence_quotes_json, revival_potential, revival_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        p["path_id"],
                        p["approach_name"],
                        p.get("active_era", ""),
                        p["why_abandoned"],
                        p.get("failure_category", "METHOD_LIMITATION"),
                        p.get("blocking_factors", ""),
                        json.dumps(p.get("supporting_doc_ids", []), ensure_ascii=False),
                        json.dumps(p.get("evidence_quotes", []), ensure_ascii=False),
                        p.get("revival_potential", "LOW"),
                        p.get("revival_reason", ""),
                    ),
                )
            self._conn.commit()

    def save_methods_benchmarks(self, run_id: str, entries: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM methods_benchmarks WHERE run_id = ?", (run_id,))
            for e in entries:
                self._conn.execute(
                    """
                    INSERT INTO methods_benchmarks (
                        run_id, entry_id, doc_id, algorithm_name, how_it_works,
                        key_equations_json, datasets_json, metrics_json,
                        baseline_results_json, compute_budget, code_url,
                        limitations_text, future_work_text
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        e["entry_id"],
                        e["doc_id"],
                        e.get("algorithm_name", "Unspecified Approach"),
                        e.get("how_it_works", ""),
                        json.dumps(e.get("key_equations", []), ensure_ascii=False),
                        json.dumps(e.get("datasets", []), ensure_ascii=False),
                        json.dumps(e.get("metrics", []), ensure_ascii=False),
                        json.dumps(e.get("baseline_results", []), ensure_ascii=False),
                        e.get("compute_budget", ""),
                        e.get("code_url", ""),
                        e.get("limitations_text", ""),
                        e.get("future_work_text", ""),
                    ),
                )
            self._conn.commit()

    def save_contradictions(self, run_id: str, items: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM contradictions WHERE run_id = ?", (run_id,))
            for i, c in enumerate(items, 1):
                cid = c.get("contradiction_id") or f"CTR-{i:03d}"
                self._conn.execute(
                    """
                    INSERT INTO contradictions (
                        run_id, contradiction_id, topic_axis, consensus_status,
                        position_a_summary, position_b_summary, divergence_reason,
                        supporting_docs_a_json, supporting_docs_b_json, resolution_notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        cid,
                        c.get("topic_axis") or c.get("topic") or "Empirical Divergence",
                        c.get("consensus_status", "MIXED_EVIDENCE"),
                        c.get("position_a_summary", ""),
                        c.get("position_b_summary", ""),
                        c.get("divergence_reason", ""),
                        json.dumps(c.get("supporting_docs_a", []), ensure_ascii=False),
                        json.dumps(c.get("supporting_docs_b", []), ensure_ascii=False),
                        c.get("resolution_notes", ""),
                    ),
                )
            self._conn.commit()

    def save_research_gaps(self, run_id: str, gaps: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM research_gaps WHERE run_id = ?", (run_id,))
            for g in gaps:
                self._conn.execute(
                    """
                    INSERT INTO research_gaps (
                        run_id, gap_id, title, category, priority_score,
                        evidence_scarcity, description, suggested_hypothesis,
                        validation_experiment, novelty_risk, supporting_doc_ids_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        run_id,
                        g["gap_id"],
                        g["title"],
                        g.get("category", "METHOD_GAP"),
                        int(g.get("priority_score") or 75),
                        g.get("evidence_scarcity", "Moderate"),
                        g.get("description", ""),
                        g.get("suggested_hypothesis", ""),
                        g.get("validation_experiment", ""),
                        g.get("novelty_risk", ""),
                        json.dumps(g.get("supporting_doc_ids", []), ensure_ascii=False),
                    ),
                )
            self._conn.commit()

    def save_synthesis_sections(self, run_id: str, sections: List[Dict[str, Any]]) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM synthesis_reports WHERE run_id = ?", (run_id,))
            for s in sections:
                self._conn.execute(
                    """
                    INSERT INTO synthesis_reports (run_id, section_id, part_num, title, markdown)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (run_id, s["id"], int(s["part_num"]), s["title"], s["markdown"]),
                )
            self._conn.commit()

    def save_checkpoint(self, run_id: str, checkpoint_key: str, doc_id: str, stage_name: str, payload: Any) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO map_checkpoints (run_id, checkpoint_key, doc_id, stage_name, payload_json, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (run_id, checkpoint_key, doc_id, stage_name, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def get_checkpoint(self, run_id: str, checkpoint_key: str) -> Optional[Any]:
        with self._lock:
            row = self._conn.execute(
                "SELECT payload_json FROM map_checkpoints WHERE run_id = ? AND checkpoint_key = ?",
                (run_id, checkpoint_key),
            ).fetchone()
            return json.loads(row["payload_json"]) if row else None

    # ─────────────────────────────────────────────────────────────────────────
    # Paginated Query Helpers for Multi-Tab Endpoints & Exporters
    # ─────────────────────────────────────────────────────────────────────────

    def list_runs(self, limit: int = 25, offset: int = 0) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM research_runs ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (limit, offset),
            ).fetchall()
            return [self._row_to_run(r) for r in rows]

    def get_run_overview(self, run_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM research_runs WHERE run_id = ?", (run_id,)).fetchone()
            if not row:
                return None
            out = self._row_to_run(row)
            sec_counts = self._conn.execute(
                "SELECT section_type, COUNT(*) AS cnt FROM raw_pages WHERE run_id = ? GROUP BY section_type",
                (run_id,),
            ).fetchall()
            out["section_page_counts"] = {r["section_type"]: r["cnt"] for r in sec_counts}
            return out

    def query_raw_vault(
        self,
        run_id: str,
        prisma_status: Optional[str] = None,
        section_type: Optional[str] = None,
        search_text: Optional[str] = None,
        limit: int = 40,
        offset: int = 0,
    ) -> Dict[str, Any]:
        with self._lock:
            src_where = ["run_id = ?"]
            src_args: List[Any] = [run_id]
            if prisma_status:
                src_where.append("prisma_status = ?")
                src_args.append(prisma_status)
            if search_text:
                src_where.append("(title LIKE ? OR abstract LIKE ? OR venue LIKE ?)")
                like = f"%{search_text}%"
                src_args.extend([like, like, like])

            total_sources = self._conn.execute(
                f"SELECT COUNT(*) FROM sources WHERE {' AND '.join(src_where)}", src_args
            ).fetchone()[0]
            src_rows = self._conn.execute(
                f"""
                SELECT * FROM sources WHERE {' AND '.join(src_where)}
                ORDER BY CASE prisma_status WHEN 'INCLUDED' THEN 0 ELSE 1 END, citation_count DESC, page_count DESC
                LIMIT ? OFFSET ?
                """,
                src_args + [limit, offset],
            ).fetchall()

            page_where = ["run_id = ?"]
            page_args: List[Any] = [run_id]
            if section_type:
                page_where.append("section_type = ?")
                page_args.append(section_type)
            if search_text:
                page_where.append("raw_text LIKE ?")
                page_args.append(f"%{search_text}%")

            total_pages = self._conn.execute(
                f"SELECT COUNT(*) FROM raw_pages WHERE {' AND '.join(page_where)}", page_args
            ).fetchone()[0]
            page_rows = self._conn.execute(
                f"""
                SELECT page_id, doc_id, page_num, section_type, heading, raw_text, word_count, tables_json, equations_json, sha256
                FROM raw_pages WHERE {' AND '.join(page_where)}
                ORDER BY doc_id, page_num LIMIT ? OFFSET ?
                """,
                page_args + [limit, offset],
            ).fetchall()

            return {
                "run_id": run_id,
                "total_sources_matching": total_sources,
                "total_pages_matching": total_pages,
                "sources": [self._row_to_source(r) for r in src_rows],
                "pages": [self._row_to_page(r) for r in page_rows],
            }

    def get_source_pages(self, run_id: str, doc_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM raw_pages WHERE run_id = ? AND doc_id = ? ORDER BY page_num",
                (run_id, doc_id),
            ).fetchall()
            return [self._row_to_page(r) for r in rows]

    def get_all_included_sources(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sources WHERE run_id = ? AND prisma_status = 'INCLUDED' ORDER BY citation_count DESC, page_count DESC",
                (run_id,),
            ).fetchall()
            return [self._row_to_source(r) for r in rows]

    def get_all_sources(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sources WHERE run_id = ? ORDER BY CASE prisma_status WHEN 'INCLUDED' THEN 0 ELSE 1 END, year DESC, citation_count DESC",
                (run_id,),
            ).fetchall()
            return [self._row_to_source(r) for r in rows]

    def get_lineage(self, run_id: str) -> Dict[str, Any]:
        with self._lock:
            sources = self.get_all_included_sources(run_id)
            edges = self._conn.execute(
                "SELECT * FROM citation_edges WHERE run_id = ?", (run_id,)
            ).fetchall()
            timeline: Dict[str, List[Dict[str, Any]]] = {}
            author_counts: Dict[str, Dict[str, Any]] = {}
            venue_counts: Dict[str, int] = {}

            scholarly_sources = [s for s in sources if s.get("source_type") in ("paper", "journal", "preprint", "clinical_trial")]
            author_pool = scholarly_sources or sources
            for s in sources:
                yr = str(s.get("year") or "Undated")
                cites = int(s.get("citation_count") or 0) if s.get("source_type") in ("paper", "journal", "preprint", "clinical_trial") else 0
                timeline.setdefault(yr, []).append({
                    "doc_id": s["doc_id"],
                    "title": s["title"],
                    "year": s.get("year"),
                    "authors": s.get("authors", [])[:3],
                    "venue": s.get("venue", ""),
                    "citation_count": cites,
                    "source_type": s.get("source_type", "paper"),
                    "url": s.get("url", ""),
                    "source_provider": s.get("source_provider", ""),
                })
                if s in author_pool:
                    for a in s.get("authors", []):
                        entry = author_counts.setdefault(a, {"author": a, "papers": 0, "citations": 0})
                        entry["papers"] += 1
                        entry["citations"] += cites
                if s.get("venue"):
                    venue_counts[s["venue"]] = venue_counts.get(s["venue"], 0) + 1

            sorted_years = sorted(
                timeline.keys(),
                key=lambda k: (1, 0) if k == "Undated" else (0, int(k)),
            )
            top_authors = sorted(author_counts.values(), key=lambda x: (x["citations"], x["papers"]), reverse=True)[:15]
            top_venues = [{"venue": k, "count": v} for k, v in sorted(venue_counts.items(), key=lambda kv: kv[1], reverse=True)[:10]]
            nar_row = self._conn.execute(
                "SELECT payload_json FROM map_checkpoints WHERE run_id = ? AND checkpoint_key = 'lineage_narrative'",
                (run_id,),
            ).fetchone()
            nar = json.loads(nar_row["payload_json"]) if nar_row else {}
            return {
                "run_id": run_id,
                "timeline": [{"year": y, "works": sorted(timeline[y], key=lambda w: w["citation_count"], reverse=True)} for y in sorted_years],
                "top_authors": top_authors,
                "top_venues": top_venues,
                "citation_edges": [dict(e) for e in edges],
                "eras": nar.get("eras", []),
                "trajectory_verdict": nar.get("trajectory_verdict", ""),
            }

    def save_lineage_narrative(self, run_id: str, eras: List[Dict[str, Any]], trajectory_verdict: str) -> None:
        self.save_checkpoint(
            run_id,
            "lineage_narrative",
            "",
            "lineage",
            {"eras": eras, "trajectory_verdict": trajectory_verdict},
        )

    def get_dead_ends(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM abandoned_paths WHERE run_id = ?", (run_id,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["supporting_doc_ids"] = json.loads(d.pop("supporting_doc_ids_json", "[]"))
                d["evidence_quotes"] = json.loads(d.pop("evidence_quotes_json", "[]"))
                out.append(d)
            return out

    def query_claims(
        self,
        run_id: str,
        verdict: Optional[str] = None,
        doc_id: Optional[str] = None,
        limit: int = 100,
        offset: int = 0,
    ) -> Dict[str, Any]:
        with self._lock:
            where = ["run_id = ?"]
            args: List[Any] = [run_id]
            if verdict:
                where.append("entailment_verdict = ?")
                args.append(verdict)
            if doc_id:
                where.append("doc_id = ?")
                args.append(doc_id)
            total = self._conn.execute(f"SELECT COUNT(*) FROM claims WHERE {' AND '.join(where)}", args).fetchone()[0]
            rows = self._conn.execute(
                f"SELECT * FROM claims WHERE {' AND '.join(where)} ORDER BY claim_id LIMIT ? OFFSET ?",
                args + [limit, offset],
            ).fetchall()
            return {"run_id": run_id, "total": total, "claims": [dict(r) for r in rows]}

    def get_methods_benchmarks(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM methods_benchmarks WHERE run_id = ?", (run_id,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                for col_key in ("key_equations", "datasets", "metrics", "baseline_results"):
                    d[col_key] = json.loads(d.pop(f"{col_key}_json", "[]"))
                out.append(d)
            return out

    def get_contradictions(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM contradictions WHERE run_id = ?", (run_id,)).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["supporting_docs_a"] = json.loads(d.pop("supporting_docs_a_json", "[]"))
                d["supporting_docs_b"] = json.loads(d.pop("supporting_docs_b_json", "[]"))
                out.append(d)
            return out

    def get_gaps_novelty(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM research_gaps WHERE run_id = ? ORDER BY priority_score DESC", (run_id,)
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["supporting_doc_ids"] = json.loads(d.pop("supporting_doc_ids_json", "[]"))
                out.append(d)
            return out

    def get_synthesis(self, run_id: str) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM synthesis_reports WHERE run_id = ? ORDER BY part_num", (run_id,)
            ).fetchall()
            return [dict(r) for r in rows]

    @staticmethod
    def _row_to_run(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        for col_key in ("sentiment", "plan", "prisma", "telemetry"):
            d[col_key] = json.loads(d.pop(f"{col_key}_json", "{}") or "{}")
        return d

    @staticmethod
    def _row_to_source(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["authors"] = json.loads(d.pop("authors_json", "[]") or "[]")
        d["reproducibility"] = json.loads(d.pop("reproducibility_json", "{}") or "{}")
        d["raw_metadata"] = json.loads(d.pop("raw_metadata_json", "{}") or "{}")
        return d

    @staticmethod
    def _row_to_page(r: sqlite3.Row) -> Dict[str, Any]:
        d = dict(r)
        d["tables"] = json.loads(d.pop("tables_json", "[]") or "[]")
        d["equations"] = json.loads(d.pop("equations_json", "[]") or "[]")
        return d


_vault_singleton: Optional[ResearchVault] = None
_vault_singleton_home: Optional[str] = None
_vault_lock = threading.Lock()


def get_vault() -> ResearchVault:
    """Return process-wide ResearchVault bound to current app-data directory."""
    global _vault_singleton, _vault_singleton_home
    cur_home = str(get_app_data_dir())
    with _vault_lock:
        if _vault_singleton is None or _vault_singleton_home != cur_home:
            if _vault_singleton is not None:
                _vault_singleton.close()
            _vault_singleton = ResearchVault()
            _vault_singleton_home = cur_home
        return _vault_singleton
