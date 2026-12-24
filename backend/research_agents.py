"""
Deep Researcher Multi-Agent Engine (Map-Reduce, Checkpointed, 100-1000+ Page Scale)
Coordinates:
  1. Research_Director -> Query strategy, discipline detection, sentiment lens
  2. Deep Crawler + Citation Snowballer + PRISMA Screener + Full-Text Harvester
  3. Section-Aware VaultPageIndex (Ollama Embeddings / FastEmbedder + BM25 RRF)
  4. Lineage_Historian ("Kisne ki, kab ki, kaha tak pahunchi")
  5. DeadEnd_Forensic_Agent ("Kyu chhodi hai" — failed/abandoned/retracted paths)
  6. Claim_Evidence_Verifier (Page-anchored Map extraction + entailment check)
  7. Mechanism_And_Benchmark_Analyst ("Kaise kaam krta hai" + datasets/metrics/code)
  8. Integrity_And_Contradiction_Auditor + Future_Scope_And_Novelty_Architect
"""
import asyncio
import hashlib
import re
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

try:
    from backend.crawler import crawl_and_ingest_topic
    from backend.decorators import AgentEvent, event_bus
    from backend.llm_manager import llm_manager
    from backend.rag_engine import VaultPageIndex, rag_store
    from backend.sentiment_analyzer import analyze_query_sentiment_async
    from backend.vault import DEPTH_PRESETS, ResearchVault, get_vault
except ImportError:
    from crawler import crawl_and_ingest_topic
    from decorators import AgentEvent, event_bus
    from llm_manager import llm_manager
    from rag_engine import VaultPageIndex, rag_store
    from sentiment_analyzer import analyze_query_sentiment_async
    from vault import DEPTH_PRESETS, ResearchVault, get_vault


_QUANT_RE = re.compile(
    r"(?:\b(?:f1|auc|roc|bleu|rouge|accuracy|precision|recall|perplexity|ndcg|mrr|pass@1)\s*(?:of|=|:)?\s*\d+(?:\.\d+)?\s*%?|"
    r"\b\d+(?:\.\d+)?\s*(?:%|percent\b|ms\b|sec\b|seconds\b|x\b|gb\b|mb\b|tb\b|flops\b|fps\b))",
    re.IGNORECASE,
)
_SAMPLE_RE = re.compile(r"\b(?:n\s*=\s*[\d,]+|\d[\d,]*\s+(?:samples|patients|participants|documents|papers|queries|tasks|trials))\b", re.IGNORECASE)
_FAILURE_RE = re.compile(
    r"\b(abandon(?:ed)?|deprecat(?:ed)?|terminat(?:ed)?|withdrawn|retract(?:ed)?|fail(?:ed|ure|s)?|"
    r"bottleneck|does not scale|cannot scale|obsolete|supersed(?:ed)?|stopped|toxicity|infeasible|"
    r"overfit|collapse|degrade[ds]?|shortcoming|unreliable)\b",
    re.IGNORECASE,
)
_DATASET_HINTS = (
    "imagenet", "cifar", "mnist", "glue", "superglue", "squad", "mmlu", "gsm8k", "humaneval",
    "ms marco", "beir", "nq", "hotpotqa", "fever", "coco", "wikitext", "pile", "c4",
    "mimic", "uk biobank", "tcga", "imagenet-1k", "math", "mbpp", "kilt",
)
_METRIC_HINTS = (
    "accuracy", "f1", "precision", "recall", "auc", "auroc", "bleu", "rouge",
    "perplexity", "mrr", "ndcg", "latency", "throughput", "flops", "pass@1", "mae", "rmse",
)


def _split_sentences(text: str) -> List[str]:
    clean = " ".join((text or "").split())
    if not clean:
        return []
    parts = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9(\[])", clean)
    return [p.strip() for p in parts if len(p.strip()) >= 35]


def _verify_quote_against_page(page_text: str, candidate_quote: str) -> Tuple[str, bool]:
    """Ensure every stored quote actually exists on (doc_id, page_num); otherwise snap to closest verified sentence."""
    norm_page = " ".join((page_text or "").split())
    norm_cand = " ".join((candidate_quote or "").split())
    if not norm_page:
        return norm_cand[:300], False
    if norm_cand and len(norm_cand) >= 24 and norm_cand.lower() in norm_page.lower():
        return norm_cand[:320], True

    cand_toks = set(re.findall(r"\b[a-zA-Z0-9]{3,}\b", norm_cand.lower()))
    best_sent = ""
    best_score = 0.0
    for sent in _split_sentences(norm_page):
        s_toks = set(re.findall(r"\b[a-zA-Z0-9]{3,}\b", sent.lower()))
        if not s_toks:
            continue
        overlap = len(cand_toks.intersection(s_toks)) / max(len(cand_toks), 1)
        if overlap > best_score:
            best_score = overlap
            best_sent = sent
    if best_sent and best_score >= 0.45:
        return best_sent[:320], True
    first_sents = _split_sentences(norm_page)
    return (first_sents[0][:300] if first_sents else norm_page[:300]), False


_NOISE_PROMPT_RE = re.compile(
    r"(?:^\s*(?:instruction|retrieved context|question|prompt|user|assistant|example(?:\s*\d+)?|input|output|answer|query|context)\s*:|"
    r"\b(?:retrieved context|user prompt|system prompt|few-shot example)\s*:|\binstruction:\s*solve\b)",
    re.IGNORECASE,
)
_TOC_MULTI_SEC_RE = re.compile(r"\b(?:section|sec\.?)\s+\d+(?:\.\d+)+", re.IGNORECASE)
_TOC_PREFIX_RE = re.compile(r"^(?:section|sec\.?|chapter)\s+\d+(?:\.\d+)*\b|^\d+(?:\.\d+){1,3}\s+[A-Z]", re.IGNORECASE)
_SELF_CONTRIB_RE = re.compile(
    r"\b(?:our\s+(?:framework|method|model|approach|system|work|paper|study|architecture)\s+(?:introduces?|proposes?|presents?|achieves?|demonstrates?|addresses?|overcomes?|mitigates?|solves?)|"
    r"we\s+(?:propose|introduce|present|design|develop|demonstrate)\s+(?:a|an|the|our)\s+(?:novel|new)?)\b",
    re.IGNORECASE,
)
_POSITIVE_MITIGATION_RE = re.compile(
    r"\b(?:to\s+(?:avoid|prevent|mitigate|address|overcome|solve|reduce)\s+\w*\s*fail|does not fail|without fail|failsafe|fail-safe)\b",
    re.IGNORECASE,
)


def _is_non_claim_snippet(sent: str) -> bool:
    """Reject illustrative prompt boxes, math-word toy examples, TOC outlines, and figure headers."""
    clean = " ".join((sent or "").split())
    if len(clean) < 35:
        return True
    if _NOISE_PROMPT_RE.search(clean):
        return True
    if re.search(r"\b(?:solve|calculate|compute|evaluate)\s+\d*[a-zA-Z]\s*[+\-*/=]", clean, re.IGNORECASE):
        return True
    if "..." in clean or "\u2026" in clean:
        return True
    if len(_TOC_MULTI_SEC_RE.findall(clean)) >= 2:
        return True
    if _TOC_PREFIX_RE.match(clean):
        return True
    if _TOC_MULTI_SEC_RE.search(clean) and not _QUANT_RE.search(clean):
        return True
    if re.match(r"^(?:figure|fig\.?|table|algorithm|listing)\s+\d+\s*[:.\-]", clean, re.IGNORECASE) and not _QUANT_RE.search(clean):
        return True
    if len(re.findall(r"\b\d+\.\d+(?:\.\d+)?\s+[A-Z]", clean)) >= 2:
        return True
    return False


def _deterministic_claims_for_doc(src: Dict[str, Any], pages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Extract evidence-backed claims deterministically from parsed pages when LLM is offline."""
    extracted: List[Dict[str, Any]] = []
    priority_pages = sorted(
        pages,
        key=lambda p: (
            0 if p.get("section_type") in ("results", "methodology", "abstract", "discussion") else 1,
            p.get("page_num", 99),
        ),
    )
    for page in priority_pages:
        if page.get("section_type") == "references":
            continue
        for sent in _split_sentences(page.get("raw_text", "")):
            if _is_non_claim_snippet(sent):
                continue
            q_hits = list(dict.fromkeys(m.group(0).strip() for m in _QUANT_RE.finditer(sent)))
            qm = bool(q_hits)
            sm = _SAMPLE_RE.search(sent)
            is_method = page.get("section_type") in ("results", "abstract") and any(
                v in sent.lower() for v in ("demonstrate", "outperform", "achieve", "reduce", "improve", "propose", "show")
            )
            if qm or sm or is_method:
                metric_str = ", ".join(q_hits[:3])
                sample_str = sm.group(0) if sm else ""
                sha = hashlib.sha256(f"{src['doc_id']}:p{page['page_num']}:{sent}".encode("utf-8")).hexdigest()[:16]
                extracted.append({
                    "doc_id": src["doc_id"],
                    "page_num": page["page_num"],
                    "section_type": page.get("section_type", "body"),
                    "claim_text": sent[:260],
                    "quantitative_metric": metric_str,
                    "sample_size": sample_str,
                    "condition_context": page.get("heading", ""),
                    "verbatim_quote": sent[:320],
                    "entailment_verdict": "SUPPORTED" if (qm or page.get("section_type") in ("results", "methodology")) else "CONDITIONAL",
                    "entailment_confidence": 0.84 if qm else 0.72,
                    "source_url": src.get("url", ""),
                    "sha256": sha,
                })
            if len(extracted) >= 3:
                return extracted
    return extracted


def _deterministic_dead_ends(
    failure_pages: List[Dict[str, Any]],
    all_sources: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """Extract abandoned paths, dead ends, terminated trials, and retracted items deterministically."""
    paths: List[Dict[str, Any]] = []
    idx = 1

    # 1. Explicit retracted, terminated, or archived sources
    for s in all_sources:
        ist = s.get("integrity_status", "ACTIVE")
        if ist in ("RETRACTED", "TERMINATED_STUDY", "ARCHIVED_REPO"):
            cat = (
                "RETRACTED_OR_INVALID" if ist == "RETRACTED"
                else ("CLINICAL_OR_TRIAL_STOPPED" if ist == "TERMINATED_STUDY" else "DEPRECATED_CODEBASE")
            )
            paths.append({
                "path_id": f"PATH-{idx:02d}",
                "approach_name": s.get("title", "Discontinued Work")[:95],
                "active_era": str(s.get("year") or "Prior Period"),
                "why_abandoned": s.get("retraction_notes") or s.get("exclusion_reason") or f"Marked as {ist} in primary registry.",
                "failure_category": cat,
                "blocking_factors": s.get("venue") or ist,
                "supporting_doc_ids": [s["doc_id"]],
                "evidence_quotes": [s.get("abstract", "")[:260]] if s.get("abstract") else [],
                "revival_potential": "NONE" if ist == "RETRACTED" else "LOW",
                "revival_reason": "Requires independent verification due to prior invalidation/termination.",
            })
            idx += 1

    # 2. Limitation / abandonment sentences across parsed full-text pages (forensic sections first)
    sec_rank = {
        "limitations": 0, "discussion": 1, "related_work": 2,
        "future_work": 3, "conclusion": 4, "abstract": 5, "code_readme": 6,
    }
    ordered_hits = sorted(
        failure_pages,
        key=lambda it: sec_rank.get((it.get("page", it)).get("section_type", "body"), 9),
    )
    seen_snippets = set()
    for item in ordered_hits:
        p = item.get("page", item)
        for sent in _split_sentences(p.get("raw_text", "")):
            if _is_non_claim_snippet(sent):
                continue
            if _SELF_CONTRIB_RE.search(sent) or _POSITIVE_MITIGATION_RE.search(sent):
                continue
            if _FAILURE_RE.search(sent):
                sig = sent[:60].lower()
                if sig in seen_snippets:
                    continue
                seen_snippets.add(sig)
                low = sent.lower()
                cat = (
                    "COMPUTE_MEMORY_WALL" if any(k in low for k in ("memory", "quadratic", "o(n^2)", "compute", "latency", "bandwidth"))
                    else ("DATA_OR_BIAS_LIMIT" if any(k in low for k in ("dataset", "data scarcity", "bias", "leakage", "annotation"))
                          else "METHOD_OR_SCALING_LIMIT")
                )
                paths.append({
                    "path_id": f"PATH-{idx:02d}",
                    "approach_name": f"{p.get('heading', 'Prior Method')} ({p.get('title', p['doc_id'])[:42]})",
                    "active_era": str(p.get("year") or "Literature Record"),
                    "why_abandoned": sent[:280],
                    "failure_category": cat,
                    "blocking_factors": p.get("section_type", "limitations"),
                    "supporting_doc_ids": [p["doc_id"]],
                    "evidence_quotes": [f"[{p['doc_id']} p.{p.get('page_num', 1)}] {sent[:280]}"],
                    "revival_potential": "MODERATE" if cat == "COMPUTE_MEMORY_WALL" else "LOW",
                    "revival_reason": (
                        "Compute-bound constraints may loosen with newer hardware/sparse kernels."
                        if cat == "COMPUTE_MEMORY_WALL"
                        else "Structural or empirical failure mode requires algorithmic redesign."
                    ),
                })
                idx += 1
                if len(paths) >= 10:
                    return paths
    return paths


def _deterministic_methods_benchmarks(
    included_sources: List[Dict[str, Any]],
    pages_by_doc: Dict[str, List[Dict[str, Any]]],
) -> List[Dict[str, Any]]:
    """Extract mechanisms, datasets, metrics, code URLs, limitations, and future work directly from parsed pages."""
    entries: List[Dict[str, Any]] = []
    # Prefer rich multi-page sources + datasets + code repos
    ranked = sorted(
        included_sources,
        key=lambda s: (len(pages_by_doc.get(s["doc_id"], [])), int(s.get("citation_count") or 0)),
        reverse=True,
    )
    for idx, src in enumerate(ranked[:18], 1):
        did = src["doc_id"]
        pages = pages_by_doc.get(did, [])
        full_txt = "\n".join(p.get("raw_text", "") for p in pages)
        low_txt = full_txt.lower()

        meth_pages = [p for p in pages if p.get("section_type") in ("methodology", "experiments_setup", "code_readme", "abstract")]
        lim_pages = [p for p in pages if p.get("section_type") == "limitations"]
        fut_pages = [p for p in pages if p.get("section_type") in ("future_work", "conclusion")]
        res_pages = [p for p in pages if p.get("section_type") == "results"]

        datasets = [ds for ds in _DATASET_HINTS if ds in low_txt]
        if src.get("source_type") == "dataset":
            datasets.insert(0, src.get("title", did))
        metrics = [m for m in _METRIC_HINTS if re.search(rf"\b{re.escape(m)}\b", low_txt)]
        equations: List[str] = []
        for p in meth_pages:
            equations.extend(p.get("equations", [])[:3])

        quant_hits = list(dict.fromkeys(m.group(0) for m in _QUANT_RE.finditer("\n".join(p.get("raw_text", "") for p in res_pages))))[:6]
        code_url = src.get("url", "") if src.get("source_provider") == "GitHub" else ""
        if not code_url:
            gh_m = re.search(r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", full_txt)
            if gh_m:
                code_url = gh_m.group(0).rstrip(".,)")

        how_txt = (meth_pages[0].get("raw_text", "")[:420] if meth_pages else src.get("abstract", "")[:350])
        lim_txt = (lim_pages[0].get("raw_text", "")[:360] if lim_pages else "")
        fut_txt = (fut_pages[0].get("raw_text", "")[:360] if fut_pages else "")

        entries.append({
            "entry_id": f"MTH-{idx:03d}",
            "doc_id": did,
            "algorithm_name": src.get("title", did)[:95],
            "how_it_works": " ".join(how_txt.split()),
            "key_equations": equations[:4],
            "datasets": datasets[:8],
            "metrics": metrics[:8],
            "baseline_results": quant_hits,
            "compute_budget": "Disclosed in paper" if any(k in low_txt for k in ("a100", "h100", "v100", "gpu hours", "tpu")) else "Unspecified",
            "code_url": code_url,
            "limitations_text": " ".join(lim_txt.split()),
            "future_work_text": " ".join(fut_txt.split()),
        })
    return entries


class DeepResearchPipeline:
    """
    Autonomous End-to-End Researcher Engine backed by Persistent ResearchVault,
    Multi-Source Deep Crawler, Citation Snowballer, and Ollama/Multi-API Map-Reduce Agents.
    """

    def __init__(self, vault: Optional[ResearchVault] = None):
        self.vault = vault or get_vault()

    async def plan_research_strategy(self, topic: str, sa: Dict[str, Any]) -> Dict[str, Any]:
        """Agent 0 (Research_Director): Expand cleaned topic into multi-angle retrieval queries."""
        lens = sa.get("research_lens", "")
        default_plan = {
            "survey_query": f"{topic} survey review foundational origins",
            "failure_query": f"{topic} limitations abandoned failed negative results bottleneck",
            "implementation_query": f"{topic} benchmark dataset github implementation",
            "research_questions": [
                f"What are the foundational origins, timeline, and key contributors of {topic}?",
                f"Why were earlier paradigms or sub-approaches in {topic} abandoned or superseded?",
                f"What datasets, benchmarks, and verifiable quantitative evidence support current claims in {topic}?",
                f"Where do empirical results contradict each other, and what high-impact novel research gaps remain?",
            ],
        }
        if not llm_manager.has_active_engine():
            return default_plan

        prompt = (
            f"Topic: \"{topic}\"\nResearch lens: \"{lens}\"\n"
            "You are planning an exhaustive systematic literature review (100-1000 pages) before a scientist writes a paper.\n"
            "Return JSON with keys:\n"
            "- survey_query: concise query (3-6 keywords) for seminal/origin/history papers\n"
            "- failure_query: concise query (3-6 keywords) to uncover failed attempts, deprecated methods, limitations, contradictions\n"
            "- implementation_query: concise query (3-6 keywords) for public benchmarks, datasets, and codebases\n"
            "- research_questions: list of 4 sharp researcher questions tailored strictly to this topic."
        )
        parsed, _ = await llm_manager.generate_json(
            prompt=prompt,
            system_prompt="You are The Boss (Research Director). Output valid JSON only.",
            agent_id="The_Boss_Planner",
            task_type="fast_analysis",
            max_tokens=500,
        )
        if isinstance(parsed, dict):
            return {
                "survey_query": str(parsed.get("survey_query") or default_plan["survey_query"]),
                "failure_query": str(parsed.get("failure_query") or default_plan["failure_query"]),
                "implementation_query": str(parsed.get("implementation_query") or default_plan["implementation_query"]),
                "research_questions": [str(q) for q in (parsed.get("research_questions") or default_plan["research_questions"])[:5]],
            }
        return default_plan

    async def extract_claims_map_reduce(
        self,
        run_id: str,
        topic: str,
        included_sources: List[Dict[str, Any]],
        pages_by_doc: Dict[str, List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Claim_Evidence_Verifier: Map pass over rich full-text sources with disk checkpoints & verbatim verification."""
        # Prioritize sources with full multi-page text first, bounded nicely cleanly for runtime
        candidates = sorted(
            included_sources,
            key=lambda s: (len(pages_by_doc.get(s["doc_id"], [])), int(s.get("citation_count") or 0)),
            reverse=True,
        )[:18]

        all_claims: List[Dict[str, Any]] = []
        pool_cnt = len(llm_manager.configured_pool_ids())
        sem = asyncio.Semaphore(max(2, pool_cnt) if pool_cnt > 1 else 2)

        async def _extract_one(idx: int, src: Dict[str, Any]) -> List[Dict[str, Any]]:
            did = src["doc_id"]
            pages = pages_by_doc.get(did, [])
            if not pages:
                return []

            ckpt_key = f"claims:{did}"
            cached = self.vault.get_checkpoint(run_id, ckpt_key)
            if isinstance(cached, list) and cached:
                return cached

            det_claims = _deterministic_claims_for_doc(src, pages)
            if not llm_manager.has_active_engine() or idx >= 10:
                self.vault.save_checkpoint(run_id, ckpt_key, did, "claims_map", det_claims)
                return det_claims

            # Pick most informative pages (Results, Methodology, Abstract, Discussion)
            target_pages = sorted(
                [p for p in pages if p.get("section_type") != "references"],
                key=lambda p: (
                    0 if p.get("section_type") in ("results", "methodology", "abstract", "discussion") else 1,
                    p.get("page_num", 99),
                ),
            )[:4]
            context_txt = "\n\n".join(
                f"[Page {p['page_num']} | section={p.get('section_type', 'body')}]\n{p['raw_text'][:1200]}"
                for p in target_pages
            )
            page_map = {p["page_num"]: p["raw_text"] for p in pages}

            prompt = (
                f"Research topic: {topic}\nPaper [{did}]: {src.get('title', '')}\n\n"
                f"EXTRACTED FULL-TEXT PAGES:\n{context_txt}\n\n"
                "Extract 2-3 verifiable empirical or methodological claims from ONLY the text above.\n"
                "Skip illustrative prompt/QA examples (e.g. 'Instruction:', 'Retrieved context:', 'Question:', toy math examples) "
                "and skip Table-of-Contents or section-roadmap sentences.\n"
                "Return JSON with key \"claims\": list of objects with fields:\n"
                "- page_num (integer from [Page X] above)\n"
                "- section_type (methodology|results|abstract|discussion|limitations)\n"
                "- claim_text (1 crisp factual sentence)\n"
                "- quantitative_metric (exact number/%/latency/score if present else empty)\n"
                "- sample_size (e.g. N=1000 if present else empty)\n"
                "- condition_context (dataset/hardware/condition)\n"
                "- verbatim_quote (exact short quote copied verbatim from that page)\n"
                "- entailment_verdict (SUPPORTED|CONDITIONAL|CONTRADICTED)"
            )
            async with sem:
                if pool_cnt <= 1 and idx > 0:
                    await asyncio.sleep(0.25)
                parsed, _ = await llm_manager.generate_json(
                    prompt=prompt,
                    system_prompt="You are a meticulous scientific Claim-to-Evidence auditor. Never invent numbers or quotes.",
                    agent_id=f"Claim_Extractor_{idx+1}",
                    task_type="map_extraction",
                    max_tokens=1100,
                    temperature=0.1,
                )

            out_list: List[Dict[str, Any]] = []
            raw_items = (parsed.get("claims") if isinstance(parsed, dict) else None) or []
            if isinstance(raw_items, list) and raw_items:
                for item in raw_items[:4]:
                    if not isinstance(item, dict) or not item.get("claim_text"):
                        continue
                    c_text = str(item["claim_text"]).strip()
                    v_quote = str(item.get("verbatim_quote") or "").strip()
                    if _NOISE_PROMPT_RE.search(c_text) or _NOISE_PROMPT_RE.search(v_quote) or _TOC_PREFIX_RE.match(c_text):
                        continue
                    pnum = int(item.get("page_num") or target_pages[0]["page_num"])
                    if pnum not in page_map:
                        pnum = target_pages[0]["page_num"]
                    anchored_quote, exact_match = _verify_quote_against_page(page_map[pnum], str(item.get("verbatim_quote") or ""))
                    verdict = str(item.get("entailment_verdict") or "SUPPORTED").upper()
                    if not exact_match and verdict == "SUPPORTED":
                        verdict = "CONDITIONAL"
                    sha = hashlib.sha256(f"{did}:p{pnum}:{anchored_quote}".encode("utf-8")).hexdigest()[:16]
                    out_list.append({
                        "doc_id": did,
                        "page_num": pnum,
                        "section_type": str(item.get("section_type") or "results"),
                        "claim_text": str(item["claim_text"]).strip(),
                        "quantitative_metric": str(item.get("quantitative_metric") or "").strip(),
                        "sample_size": str(item.get("sample_size") or "").strip(),
                        "condition_context": str(item.get("condition_context") or "").strip(),
                        "verbatim_quote": anchored_quote,
                        "entailment_verdict": verdict if verdict in ("SUPPORTED", "CONDITIONAL", "CONTRADICTED", "INSUFFICIENT_EVIDENCE") else "CONDITIONAL",
                        "entailment_confidence": 0.91 if exact_match else 0.62,
                        "source_url": src.get("url", ""),
                        "sha256": sha,
                    })

            final_claims = out_list or det_claims
            self.vault.save_checkpoint(run_id, ckpt_key, did, "claims_map", final_claims)
            return final_claims

        per_doc = await asyncio.gather(*[_extract_one(i, s) for i, s in enumerate(candidates)])
        cid_counter = 1
        for group in per_doc:
            for c in group:
                c["claim_id"] = f"CLM-{cid_counter:03d}"
                all_claims.append(c)
                cid_counter += 1

        self.vault.save_claims(run_id, all_claims)
        return all_claims

    async def analyze_dead_ends_and_failures(
        self,
        run_id: str,
        topic: str,
        page_index: VaultPageIndex,
        all_sources: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """DeadEnd_Forensic_Agent: Answers 'Kyu chhodi hai' (why prior approaches failed or were abandoned)."""
        failure_hits = await page_index.search_async(
            query=f"{topic} abandoned deprecated failed limitation bottleneck terminated why stopped negative",
            section_types=["limitations", "discussion", "related_work", "future_work", "conclusion"],
            top_k=12,
        )
        if len(failure_hits) < 6:
            broad_hits = await page_index.search_async(
                query=f"{topic} failed limitation bottleneck deprecated obsolete withdrawn negative result",
                section_types=["abstract", "code_readme", "web_body", "body"],
                top_k=10,
            )
            seen_pages = {(h["page"]["doc_id"], h["page"]["page_num"]) for h in failure_hits}
            for h in broad_hits:
                key = (h["page"]["doc_id"], h["page"]["page_num"])
                if key not in seen_pages:
                    failure_hits.append(h)
                    seen_pages.add(key)

        det_paths = _deterministic_dead_ends(failure_hits, all_sources)

        if not llm_manager.has_active_engine() or not (failure_hits or det_paths):
            self.vault.save_abandoned_paths(run_id, det_paths)
            return det_paths

        evidence_brief = "\n\n".join(
            f"[{h['page']['doc_id']} p.{h['page']['page_num']} ({h['page'].get('year') or 'nd'}) sec={h['page'].get('section_type')}] "
            f"{h['page']['title']}: {h['page']['raw_text'][:550]}"
            for h in failure_hits[:10]
        )
        quarantined_brief = "\n".join(
            f"- [{s['doc_id']}] ({s.get('integrity_status')}) {s['title']}: {s.get('retraction_notes') or s.get('exclusion_reason')}"
            for s in all_sources if s.get("integrity_status") in ("RETRACTED", "TERMINATED_STUDY", "ARCHIVED_REPO")
        )
        prompt = (
            f"Topic: {topic}\n\nEVIDENCE FROM LIMITATIONS, POSTMORTEMS & RELATED WORK:\n{evidence_brief}\n\n"
            f"RETRACTED / TERMINATED / ARCHIVED SIGNALS:\n{quarantined_brief or 'None detected'}\n\n"
            "As DeadEnd_Forensic_Agent, identify 3-6 specific earlier approaches, hypotheses, or methods that failed, were abandoned, "
            "hit scaling/accuracy/safety walls, or were retracted ('kyu chhodi hai'). Never invent approaches not evidenced above, "
            "and NEVER report positive self-contributions (e.g. 'Our framework introduces...') as abandoned paths.\n"
            "Return JSON key \"abandoned_paths\" as list of objects:\n"
            "- approach_name\n- active_era (e.g. '2019-2022')\n- why_abandoned (exact causal explanation anchored in evidence)\n"
            "- failure_category (COMPUTE_MEMORY_WALL|ACCURACY_OR_SCALING_CEILING|DATA_OR_BIAS_LIMIT|SAFETY_OR_REGULATORY|RETRACTED_OR_INVALID|DEPRECATED_CODEBASE)\n"
            "- blocking_factors\n- supporting_doc_ids (list of [doc_id] strings)\n- evidence_quotes (short quotes)\n"
            "- revival_potential (HIGH|MODERATE|LOW|NONE)\n- revival_reason"
        )
        parsed, _ = await llm_manager.generate_json(
            prompt=prompt,
            system_prompt="You are DeadEnd_Forensic_Agent analyzing abandoned scientific approaches strictly from evidence.",
            agent_id="DeadEnd_Forensic",
            task_type="reduce_synthesis",
            max_tokens=1600,
        )
        raw_paths = (parsed.get("abandoned_paths") if isinstance(parsed, dict) else None) or []
        valid: List[Dict[str, Any]] = []
        for idx, item in enumerate(raw_paths[:8], 1):
            if isinstance(item, dict) and item.get("approach_name") and item.get("why_abandoned"):
                why_txt = str(item["why_abandoned"]).strip()
                if _SELF_CONTRIB_RE.match(why_txt):
                    continue
                valid.append({
                    "path_id": f"PATH-{idx:02d}",
                    "approach_name": str(item["approach_name"]).strip(),
                    "active_era": str(item.get("active_era") or "Prior Research").strip(),
                    "why_abandoned": why_txt,
                    "failure_category": str(item.get("failure_category") or "METHOD_LIMITATION").strip(),
                    "blocking_factors": str(item.get("blocking_factors") or "").strip(),
                    "supporting_doc_ids": [str(d).strip("[]") for d in (item.get("supporting_doc_ids") or [])],
                    "evidence_quotes": [str(q) for q in (item.get("evidence_quotes") or [])],
                    "revival_potential": str(item.get("revival_potential") or "LOW").upper(),
                    "revival_reason": str(item.get("revival_reason") or "").strip(),
                })
        final_paths = valid or det_paths
        self.vault.save_abandoned_paths(run_id, final_paths)
        return final_paths

    async def analyze_methods_and_benchmarks(
        self,
        run_id: str,
        topic: str,
        page_index: VaultPageIndex,
        included_sources: List[Dict[str, Any]],
        pages_by_doc: Dict[str, List[Dict[str, Any]]],
    ) -> List[Dict[str, Any]]:
        """Mechanism_And_Benchmark_Analyst: Answers 'Kaise kaam krta hai', datasets, metrics & SOTA baselines."""
        det_methods = _deterministic_methods_benchmarks(included_sources, pages_by_doc)
        if not llm_manager.has_active_engine() or not det_methods:
            self.vault.save_methods_benchmarks(run_id, det_methods)
            return det_methods

        meth_hits = await page_index.search_async(
            query=f"{topic} architecture algorithm equations datasets benchmark metrics hyperparameters",
            section_types=["methodology", "experiments_setup", "results", "code_readme", "abstract"],
            top_k=10,
        )
        brief = "\n\n".join(
            f"[{h['page']['doc_id']} p.{h['page']['page_num']} sec={h['page'].get('section_type')}] {h['page']['title']}:\n{h['page']['raw_text'][:520]}"
            for h in meth_hits[:8]
        )
        prompt = (
            f"Topic: {topic}\n\nMETHODOLOGY & BENCHMARK PAGES:\n{brief}\n\n"
            "Summarize 3-6 core methods/architectures/benchmarks for how works in this topic operate ('kaise kaam krta hai').\n"
            "Return JSON key \"methods\" list of objects: "
            "{doc_id, algorithm_name, how_it_works, key_equations (list), datasets (list), metrics (list), baseline_results (list), compute_budget, code_url, limitations_text, future_work_text}."
        )
        parsed, _ = await llm_manager.generate_json(
            prompt=prompt,
            system_prompt="You extract concrete algorithms, equations, datasets, and baseline metrics strictly from retrieved pages.",
            agent_id="Mechanism_Analyst",
            task_type="reduce_synthesis",
            max_tokens=1500,
        )
        raw_methods = (parsed.get("methods") if isinstance(parsed, dict) else None) or []
        valid: List[Dict[str, Any]] = []
        valid_ids = {s["doc_id"] for s in included_sources}
        for idx, m in enumerate(raw_methods[:8], 1):
            if not isinstance(m, dict) or not m.get("algorithm_name"):
                continue
            did = str(m.get("doc_id") or "").strip("[]")
            if did not in valid_ids and det_methods:
                did = det_methods[0]["doc_id"]
            valid.append({
                "entry_id": f"MTH-{idx:03d}",
                "doc_id": did,
                "algorithm_name": str(m["algorithm_name"]).strip(),
                "how_it_works": str(m.get("how_it_works") or "").strip(),
                "key_equations": [str(x) for x in (m.get("key_equations") or [])],
                "datasets": [str(x) for x in (m.get("datasets") or [])],
                "metrics": [str(x) for x in (m.get("metrics") or [])],
                "baseline_results": [str(x) for x in (m.get("baseline_results") or [])],
                "compute_budget": str(m.get("compute_budget") or "Unspecified"),
                "code_url": str(m.get("code_url") or ""),
                "limitations_text": str(m.get("limitations_text") or ""),
                "future_work_text": str(m.get("future_work_text") or ""),
            })
        # Append dataset & repo rows discovered deterministically if not already covered
        seen_dids = {v["doc_id"] for v in valid}
        for d in det_methods:
            if d["doc_id"] not in seen_dids and len(valid) < 12:
                d["entry_id"] = f"MTH-{len(valid)+1:03d}"
                valid.append(d)
                seen_dids.add(d["doc_id"])

        final_methods = valid or det_methods
        self.vault.save_methods_benchmarks(run_id, final_methods)
        return final_methods

    async def analyze_contradictions_and_future_gaps(
        self,
        run_id: str,
        topic: str,
        claims: List[Dict[str, Any]],
        abandoned_paths: List[Dict[str, Any]],
        methods_benchmarks: List[Dict[str, Any]],
        page_index: VaultPageIndex,
    ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
        """Auditor + Novelty Architect: Cross-study conflicts + clustered Future Scopes + Starter Hypotheses."""
        fut_hits = await page_index.search_async(
            query=f"{topic} future work open direction unexplored challenge hypothesis next step",
            section_types=["future_work", "limitations", "conclusion", "discussion"],
            top_k=10,
        )

        # Deterministic fallbacks anchored cleanly in extracted evidence
        det_contradictions: List[Dict[str, Any]] = []
        if len(claims) >= 2:
            cond_claims = [c for c in claims if c.get("entailment_verdict") != "SUPPORTED"]
            sup_claims = [c for c in claims if c.get("entailment_verdict") == "SUPPORTED"]
            det_contradictions.append({
                "contradiction_id": "CTR-001",
                "topic": f"Empirical Generalization & Metric Trade-offs in {topic}",
                "topic_axis": f"Empirical Generalization in {topic}",
                "consensus_status": "MIXED_EVIDENCE" if cond_claims else "CONVERGENT_WITH_CAVEATS",
                "position_a_summary": sup_claims[0]["claim_text"] if sup_claims else claims[0]["claim_text"],
                "position_b_summary": (
                    cond_claims[0]["claim_text"]
                    if cond_claims
                    else (abandoned_paths[0]["why_abandoned"] if abandoned_paths else claims[-1]["claim_text"])
                ),
                "divergence_reason": (
                    abandoned_paths[0]["why_abandoned"][:200]
                    if abandoned_paths
                    else "Differences in benchmark split coverage, dataset scale, and reporting detail."
                ),
                "supporting_docs_a": [c["doc_id"] for c in sup_claims[:3]],
                "supporting_docs_b": [c["doc_id"] for c in cond_claims[:3]],
                "resolution_notes": "Compare sample size, benchmark contamination, and ablation fairness directly in Section 8.",
            })

        det_gaps: List[Dict[str, Any]] = []
        if abandoned_paths:
            revivable = [p for p in abandoned_paths if p.get("revival_potential") in ("HIGH", "MODERATE")]
            target_p = revivable[0] if revivable else abandoned_paths[0]
            det_gaps.append({
                "gap_id": "GAP-01",
                "title": f"Overcoming Failure Mode: {target_p['approach_name'][:72]}",
                "category": target_p.get("failure_category", "METHOD_GAP"),
                "priority_score": 89,
                "evidence_scarcity": "High",
                "description": target_p["why_abandoned"],
                "suggested_hypothesis": f"Addressing {target_p['blocking_factors'] or 'the observed bottleneck'} restores viability cleanly.",
                "validation_experiment": "Benchmark constrained modification against current SOTA baselines identified in Section 10.",
                "novelty_risk": "Moderate — inspect prior attempts in supporting_doc_ids.",
                "supporting_doc_ids": target_p.get("supporting_doc_ids", []),
            })
        for idx, hit in enumerate(fut_hits[:4], len(det_gaps) + 1):
            p = hit["page"]
            det_gaps.append({
                "gap_id": f"GAP-{idx:02d}",
                "title": f"Open Horizon from {p.get('title', p['doc_id'])[:65]}",
                "category": "FUTURE_SCOPE",
                "priority_score": max(65, 86 - idx * 4),
                "evidence_scarcity": "High",
                "description": p.get("raw_text", "")[:260],
                "suggested_hypothesis": f"Investigate extending [{p['doc_id']}] across out-of-distribution settings.",
                "validation_experiment": "Multi-dataset ablation measuring statistical variance across seeds.",
                "novelty_risk": "Low — directly surfaced from paper Limitations/Future Work.",
                "supporting_doc_ids": [p["doc_id"]],
            })

        if not llm_manager.has_active_engine():
            self.vault.save_contradictions(run_id, det_contradictions)
            self.vault.save_research_gaps(run_id, det_gaps)
            return det_contradictions, det_gaps

        claims_txt = "\n".join(
            f"- [{c['claim_id']} | {c['doc_id']} p.{c['page_num']}] ({c['entailment_verdict']}) {c['claim_text']}"
            for c in claims[:14]
        )
        paths_txt = "\n".join(
            f"- [{p['path_id']}] {p['approach_name']} ({p['failure_category']}): {p['why_abandoned']}"
            for p in abandoned_paths[:6]
        )
        fut_txt = "\n".join(
            f"- [{h['page']['doc_id']} p.{h['page']['page_num']}] {h['page']['title']}: {h['page']['raw_text'][:420]}"
            for h in fut_hits[:6]
        )

        prompt = (
            f"Topic: {topic}\n\nEXTRACTED CLAIMS:\n{claims_txt}\n\nABANDONED PATHS:\n{paths_txt}\n\n"
            f"LIMITATIONS & FUTURE WORK SECTIONS:\n{fut_txt}\n\n"
            "Identify:\n"
            "1) 'contradictions': 2-4 concrete conflicts, mixed findings, or methodological tensions across cited sources "
            "({topic_axis, consensus_status, position_a_summary, position_b_summary, divergence_reason, supporting_docs_a, supporting_docs_b, resolution_notes}).\n"
            "2) 'gaps': 4-6 high-impact novel Research Gaps & Future Scopes a researcher can turn into a publishable paper "
            "({gap_id, title, category, priority_score (0-100), evidence_scarcity, description, suggested_hypothesis, validation_experiment, novelty_risk, supporting_doc_ids}).\n"
            "Return strictly valid JSON with keys \"contradictions\" and \"gaps\"."
        )
        parsed, _ = await llm_manager.generate_json(
            prompt=prompt,
            system_prompt="You are a Peer-Review Auditor & Novelty Architect. Ground contradictions and future hypotheses strictly in provided evidence.",
            agent_id="Novelty_Architect",
            task_type="reduce_synthesis",
            max_tokens=1800,
        )

        final_contra = det_contradictions
        final_gaps = det_gaps
        if isinstance(parsed, dict):
            raw_c = parsed.get("contradictions")
            if isinstance(raw_c, list) and raw_c:
                cleaned_c = []
                for i, c in enumerate(raw_c[:5], 1):
                    if isinstance(c, dict) and (c.get("topic_axis") or c.get("divergence_reason")):
                        cleaned_c.append({
                            "contradiction_id": f"CTR-{i:03d}",
                            "topic": str(c.get("topic_axis") or topic),
                            "topic_axis": str(c.get("topic_axis") or topic),
                            "consensus_status": str(c.get("consensus_status") or "MIXED_EVIDENCE"),
                            "position_a_summary": str(c.get("position_a_summary") or ""),
                            "position_b_summary": str(c.get("position_b_summary") or ""),
                            "divergence_reason": str(c.get("divergence_reason") or ""),
                            "supporting_docs_a": [str(x).strip("[]") for x in (c.get("supporting_docs_a") or [])],
                            "supporting_docs_b": [str(x).strip("[]") for x in (c.get("supporting_docs_b") or [])],
                            "resolution_notes": str(c.get("resolution_notes") or ""),
                        })
                if cleaned_c:
                    final_contra = cleaned_c

            raw_g = parsed.get("gaps")
            if isinstance(raw_g, list) and raw_g:
                cleaned_g = []
                for i, g in enumerate(raw_g[:7], 1):
                    if isinstance(g, dict) and g.get("title"):
                        cleaned_g.append({
                            "gap_id": str(g.get("gap_id") or f"GAP-{i:02d}"),
                            "title": str(g["title"]).strip(),
                            "category": str(g.get("category") or "METHOD_GAP"),
                            "priority_score": int(g.get("priority_score") or 80),
                            "evidence_scarcity": str(g.get("evidence_scarcity") or "High"),
                            "description": str(g.get("description") or ""),
                            "suggested_hypothesis": str(g.get("suggested_hypothesis") or ""),
                            "validation_experiment": str(g.get("validation_experiment") or ""),
                            "novelty_risk": str(g.get("novelty_risk") or ""),
                            "supporting_doc_ids": [str(x).strip("[]") for x in (g.get("supporting_doc_ids") or [])],
                        })
                if cleaned_g:
                    final_gaps = cleaned_g

        self.vault.save_contradictions(run_id, final_contra)
        self.vault.save_research_gaps(run_id, final_gaps)
        return final_contra, final_gaps

    @staticmethod
    def _deterministic_lineage_eras(topic: str, timeline: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], str]:
        """Group retrieved timeline buckets into chronological research eras from verified metadata."""
        if not timeline:
            return [], ""

        dated = [b for b in timeline if str(b.get("year", "")).isdigit()]
        undated = [b for b in timeline if not str(b.get("year", "")).isdigit()]
        dated.sort(key=lambda b: int(b["year"]))
        ordered = dated or undated
        if not ordered:
            return [], ""

        n = len(ordered)
        if n == 1:
            groups = [("Retrieved Corpus Milestone", ordered)]
        elif n == 2:
            groups = [("Early Corpus Foundations", ordered[:1]), ("Recent Developments & Current State", ordered[1:])]
        else:
            cut1 = max(1, n // 3)
            cut2 = max(cut1 + 1, (2 * n) // 3)
            groups = [
                ("Early Foundations & Problem Framing", ordered[:cut1]),
                ("Methodological Expansion & Scaling", ordered[cut1:cut2]),
                ("Recent Wave & Current SOTA", ordered[cut2:]),
            ]

        eras: List[Dict[str, Any]] = []
        all_works: List[Tuple[str, Dict[str, Any]]] = []
        for label, chunk in groups:
            if not chunk:
                continue
            yrs = [str(b["year"]) for b in chunk]
            span = yrs[0] if len(yrs) == 1 else f"{yrs[0]}-{yrs[-1]}"
            works = [w for b in chunk for w in (b.get("works") or [])]
            for b in chunk:
                for w in (b.get("works") or []):
                    all_works.append((str(b.get("year")), w))
            top_w = sorted(works, key=lambda w: int(w.get("citation_count") or 0), reverse=True)[:3]
            refs = [str(w["doc_id"]).strip("[]") for w in top_w if w.get("doc_id")]
            titles_str = "; ".join(
                f"[{w['doc_id']}] {str(w.get('title') or '')[:65]} ({int(w.get('citation_count') or 0)} cites)"
                for w in top_w
            )
            eras.append({
                "era_label": label,
                "year_span": span,
                "milestone_summary": f"Indexed {len(works)} work(s) in {topic}. Anchor milestones: {titles_str}.",
                "key_doc_ids": refs,
            })

        if all_works:
            top_yr, top_anchor = max(all_works, key=lambda pw: int(pw[1].get("citation_count") or 0))
            first_yr = str(ordered[0]["year"])
            last_yr = str(ordered[-1]["year"])
            verdict = (
                f"Vault spans {first_yr} to {last_yr} across {len(all_works)} chronological milestones on {topic}; "
                f"highest-cited anchor is [{top_anchor['doc_id']}] ({top_yr}, {int(top_anchor.get('citation_count') or 0)} citations)."
            )
        else:
            verdict = ""
        return eras, verdict

    async def build_lineage_narrative(
        self,
        run_id: str,
        topic: str,
        lineage_raw: Dict[str, Any],
    ) -> Dict[str, Any]:
        """Lineage_Historian: Builds structured historical evolution ('Kisne ki, kab ki, kaha tak')."""
        timeline = lineage_raw.get("timeline", [])
        det_eras, det_verdict = self._deterministic_lineage_eras(topic, timeline)
        if not llm_manager.has_active_engine() or not timeline:
            self.vault.save_lineage_narrative(run_id, det_eras, det_verdict)
            return {**lineage_raw, "eras": det_eras, "trajectory_verdict": det_verdict}

        dated_tl = sorted(
            [b for b in timeline if str(b.get("year", "")).isdigit()],
            key=lambda b: int(b["year"]),
        ) or timeline
        tl_brief = "\n".join(
            f"- {yr_blk['year']}: " + "; ".join(
                f"[{w['doc_id']}] {w['title']} ({w['citation_count']} cites, {', '.join(w['authors'][:2]) or 'Anon'})"
                for w in yr_blk["works"][:4]
            )
            for yr_blk in dated_tl[-14:]
        )
        prompt = (
            f"Topic: {topic}\n\nCHRONOLOGICAL TIMELINE FROM VAULT:\n{tl_brief}\n\n"
            "Group this real timeline into 3-4 historical eras answering 'Who initiated this, when, key inflection breakthroughs, and current SOTA'.\n"
            "Return JSON key \"eras\" list of {era_label, year_span, milestone_summary, key_doc_ids (list)} plus \"trajectory_verdict\" string."
        )
        parsed, _ = await llm_manager.generate_json(
            prompt=prompt,
            system_prompt="You are a Scientific Historian mapping actual publication timelines without inventing milestones.",
            agent_id="Lineage_Historian",
            task_type="reduce_synthesis",
            max_tokens=1400,
        )
        raw_eras = (parsed.get("eras") if isinstance(parsed, dict) else None) or []
        clean_eras: List[Dict[str, Any]] = []
        if isinstance(raw_eras, list):
            for e in raw_eras[:6]:
                if isinstance(e, dict) and (e.get("era_label") or e.get("milestone_summary")):
                    clean_eras.append({
                        "era_label": str(e.get("era_label") or "Research Phase").strip(),
                        "year_span": str(e.get("year_span") or "").strip(),
                        "milestone_summary": str(e.get("milestone_summary") or "").strip(),
                        "key_doc_ids": [str(x).strip("[]") for x in (e.get("key_doc_ids") or [])],
                    })
        final_eras = clean_eras or det_eras
        verdict = str((parsed.get("trajectory_verdict") if isinstance(parsed, dict) else "") or "").strip() or det_verdict
        self.vault.save_lineage_narrative(run_id, final_eras, verdict)
        return {**lineage_raw, "eras": final_eras, "trajectory_verdict": verdict}

    async def run(
        self,
        user_query: str,
        sentiment_analysis: Optional[Dict[str, Any]] = None,
        depth_tier: str = "standard",
    ) -> Dict[str, Any]:
        """Execute full deep researcher pipeline and persist everything to ResearchVault."""
        sa = sentiment_analysis or await analyze_query_sentiment_async(user_query)
        topic = (sa.get("clean_topic") or user_query).strip()
        if depth_tier not in DEPTH_PRESETS:
            depth_tier = "standard"

        run_id = self.vault.create_run(
            raw_query=sa.get("raw_query", user_query.strip()),
            clean_topic=topic,
            depth_tier=depth_tier,
            sentiment=sa,
        )

        try:
            await event_bus.emit(AgentEvent(
                agent_id="The_Boss",
                status="thinking",
                action_log=f"Research Director planning {depth_tier} systematic crawl for '{topic}' (Run {run_id})...",
                desk_id=0,
                progress=20.0,
                overall_progress=8.0,
                data={"run_id": run_id, "depth_tier": depth_tier},
            ))

            plan = await self.plan_research_strategy(topic, sa)
            self.vault.update_run_progress(run_id, progress_stage="crawling_sources", plan=plan)

            async def _crawl_cb(pages_done: int, budget: int, msg: str):
                pct = min(95.0, (pages_done / max(budget, 1)) * 100.0)
                await event_bus.emit(AgentEvent(
                    agent_id="Dr_Arxiv",
                    status="retrieving",
                    action_log=f"[{run_id}] {msg} (target budget: {budget} pages)...",
                    desk_id=1,
                    progress=pct,
                    overall_progress=12.0 + (pct * 0.30),
                ))

            crawl_res = await crawl_and_ingest_topic(
                self.vault,
                run_id,
                topic,
                query_variants=plan,
                depth_tier=depth_tier,
                on_progress=_crawl_cb,
            )

            crawl_res["depth_tier"] = depth_tier
            included = crawl_res["included_sources"]
            excluded = crawl_res["excluded_sources"]
            prisma = crawl_res["prisma"]

            # Merge any user-uploaded /api/ingest custom documents into the run's Persistent Vault
            custom_by_doc: Dict[str, List[Dict[str, Any]]] = {}
            for col in rag_store.collections.values():
                for ch in col.chunks:
                    if ch.is_custom or ch.doc_id in rag_store.custom_doc_ids:
                        custom_by_doc.setdefault(ch.doc_id, []).append(ch.to_dict())
            existing_ids = {s["doc_id"] for s in included}
            for c_did, c_chunks in custom_by_doc.items():
                if c_did in existing_ids:
                    continue
                first_c = c_chunks[0]
                src_entry = {
                    "doc_id": c_did,
                    "title": first_c.get("title", c_did),
                    "authors": [first_c.get("authors") or "User Upload"],
                    "year": None,
                    "venue": "Custom Upload (/api/ingest)",
                    "source_provider": "UserUpload",
                    "source_type": "custom_upload",
                    "url": first_c.get("url", ""),
                    "doi": first_c.get("doi", ""),
                    "citation_count": 0,
                    "abstract": first_c.get("text", "")[:400],
                    "prisma_status": "INCLUDED",
                    "integrity_status": "ACTIVE",
                }
                self.vault.upsert_sources(run_id, [src_entry])
                c_pages = [
                    {
                        "page_num": p_idx,
                        "section_type": "body",
                        "heading": ch_d.get("section", "Uploaded Document"),
                        "text": ch_d.get("text", ""),
                        "word_count": len((ch_d.get("text") or "").split()),
                    }
                    for p_idx, ch_d in enumerate(c_chunks, 1)
                ]
                self.vault.save_raw_pages(run_id, c_did, c_pages)
                included.insert(0, {**src_entry, "page_count": len(c_pages)})
                crawl_res["total_pages_indexed"] += len(c_pages)

            await event_bus.emit(AgentEvent(
                agent_id="Data_Dex",
                status="retrieving",
                action_log=(
                    f"PRISMA screened {prisma['candidates_found']} candidates -> {len(included)} included "
                    f"({crawl_res['total_pages_indexed']} full pages indexed, {prisma.get('snowball_discovered', 0)} snowballed)."
                ),
                desk_id=3,
                progress=100.0,
                overall_progress=45.0,
                data={"prisma": prisma, "run_id": run_id},
            ))

            # Load raw full-text pages grouped by doc_id and build section-aware hybrid index
            all_sources = self.vault.get_all_sources(run_id)
            pages_by_doc: Dict[str, List[Dict[str, Any]]] = {
                s["doc_id"]: self.vault.get_source_pages(run_id, s["doc_id"])
                for s in included
            }
            page_index = VaultPageIndex()
            await page_index.build_from_vault_async(self.vault, run_id)

            # Audit source integrity & dynamic 5-factor reproducibility cards
            integrity_cards = []
            repro_cards = []
            for src in included[:20]:
                pages = pages_by_doc.get(src["doc_id"], [])
                combined_text = "\n".join(p.get("raw_text", "") for p in pages[:4])
                integrity_cards.append({
                    "doc_id": src["doc_id"],
                    "title": src["title"],
                    "doi": src.get("doi", ""),
                    "url": src.get("url", ""),
                    "platform": src.get("source_provider", ""),
                    "status": src.get("integrity_status", "ACTIVE"),
                    "retraction_detected": src.get("integrity_status") == "RETRACTED",
                    "correction_detected": src.get("integrity_status") == "CORRECTED",
                    "recommendation": "SAFE_TO_CITE" if src.get("integrity_status") != "RETRACTED" else "DO_NOT_CITE",
                    "notes": f"Verified {src.get('source_provider')} ({len(pages)} parsed page(s)).",
                })
                card = rag_store.inspect_reproducibility(
                    src["doc_id"],
                    chunk={"doc_id": src["doc_id"], "title": src["title"], "text": combined_text, "platform": src.get("source_provider", "")},
                )
                repro_cards.append(card)
                src["reproducibility_score"] = card.get("total_score", 0)
                src["reproducibility"] = card
            self.vault.upsert_sources(run_id, included[:20])

            # Parallel Tier-2 Forensic Research Agents
            await event_bus.emit(AgentEvent(
                agent_id="Ryan_Consensus",
                status="contradictions",
                action_log=f"Running Lineage Historian, Dead-End Forensics ('kyu chhodi'), Claim Entailment & Method extraction across {crawl_res['total_pages_indexed']} pages...",
                desk_id=5,
                progress=40.0,
                overall_progress=55.0,
            ))

            lineage_raw = self.vault.get_lineage(run_id)
            claims_task = self.extract_claims_map_reduce(run_id, topic, included, pages_by_doc)
            dead_ends_task = self.analyze_dead_ends_and_failures(run_id, topic, page_index, all_sources)
            methods_task = self.analyze_methods_and_benchmarks(run_id, topic, page_index, included, pages_by_doc)
            lineage_task = self.build_lineage_narrative(run_id, topic, lineage_raw)

            claims, abandoned_paths, methods_benchmarks, lineage = await asyncio.gather(
                claims_task, dead_ends_task, methods_task, lineage_task
            )

            await event_bus.emit(AgentEvent(
                agent_id="Pam_Reproduce",
                status="auditing",
                action_log=f"Audited {len(claims)} claims, {len(abandoned_paths)} abandoned paths, {len(methods_benchmarks)} methods/benchmarks; detecting gaps & contradictions...",
                desk_id=4,
                progress=85.0,
                overall_progress=78.0,
            ))

            contradictions, gaps = await self.analyze_contradictions_and_future_gaps(
                run_id, topic, claims, abandoned_paths, methods_benchmarks, page_index
            )

            safe_c = sum(1 for c in integrity_cards if not c.get("retraction_detected"))
            retracted_found = sum(1 for s in excluded if s.get("prisma_status") == "EXCLUDED_RETRACTED")
            audit_verdict = {
                "groundedness_rating": f"{'A+' if retracted_found == 0 else 'A (Retractions Quarantined)'} — Vault Verified",
                "safe_to_cite_count": safe_c,
                "red_flags_caught": retracted_found,
                "audit_note": f"PRISMA quarantined {retracted_found} retracted work(s); {len(claims)} full-text page claims verified.",
            }

            sections = self._compile_researcher_sections(
                run_id=run_id,
                topic=topic,
                sa=sa,
                plan=plan,
                prisma=prisma,
                crawl_res=crawl_res,
                included=included,
                excluded=excluded,
                lineage=lineage,
                abandoned_paths=abandoned_paths,
                claims=claims,
                methods_benchmarks=methods_benchmarks,
                contradictions=contradictions,
                gaps=gaps,
                integrity_cards=integrity_cards,
                audit_verdict=audit_verdict,
                repro_cards=repro_cards,
            )
            self.vault.save_synthesis_sections(run_id, sections)

            full_dossier = "\n\n---\n\n".join(s["markdown"] for s in sections)
            citations_compat = [
                {
                    "doc_id": s["doc_id"],
                    "title": s["title"],
                    "authors": ", ".join(s.get("authors", [])[:3]) or "Unspecified",
                    "platform": s.get("source_provider", ""),
                    "doi": s.get("doi", ""),
                    "url": s.get("url", ""),
                    "year": s.get("year"),
                    "citation_count": s.get("citation_count", 0),
                    "page_count": s.get("page_count", 0),
                    "text": (s.get("abstract") or "")[:400],
                }
                for s in included
            ]
            claims_compat = [
                {
                    "claim_id": c["claim_id"],
                    "statement": c["claim_text"],
                    "support_state": c["entailment_verdict"],
                    "sha256": c["sha256"],
                    "evidence": {
                        "doc_id": c["doc_id"],
                        "page_num": c["page_num"],
                        "section": c["section_type"],
                        "quote": c["verbatim_quote"],
                        "url": c["source_url"],
                        "quantitative_metric": c.get("quantitative_metric", ""),
                        "sample_size": c.get("sample_size", ""),
                    },
                }
                for c in claims
            ]

            llm_telemetry = llm_manager.get_status()
            self.vault.update_run_progress(
                run_id,
                status="completed",
                progress_stage="completed",
                prisma=prisma,
                telemetry=llm_telemetry,
                completed=True,
            )

            overview = self.vault.get_run_overview(run_id)
            payload = {
                "run_id": run_id,
                "depth_tier": depth_tier,
                "query": topic,
                "raw_query": sa.get("raw_query", user_query.strip()),
                "sentiment_analysis": sa,
                "overview": overview,
                "prisma": prisma,
                "total_pages_indexed": crawl_res["total_pages_indexed"],
                "total_words_indexed": crawl_res["total_words_indexed"],
                "lineage": lineage,
                "dead_ends": abandoned_paths,
                "abandoned_paths": abandoned_paths,
                "methods_benchmarks": methods_benchmarks,
                "dossier": full_dossier,
                "dossier_sections": sections,
                "citations": citations_compat,
                "raw_sources": all_sources,
                "audit": audit_verdict,
                "gaps": gaps,
                "integrity": integrity_cards,
                "reproducibility": repro_cards,
                "contradictions": contradictions,
                "claims": claims_compat,
                "claims_detailed": claims,
                "llm_telemetry": llm_telemetry,
            }

            await event_bus.emit(AgentEvent(
                agent_id="The_Boss",
                status="done",
                action_log=(
                    f"Deep Researcher Run {run_id} completed for '{topic}': "
                    f"{crawl_res['total_pages_indexed']} pages, {len(included)} sources, "
                    f"{len(claims)} page-verified claims, {len(abandoned_paths)} abandoned paths analyzed."
                ),
                desk_id=0,
                progress=100.0,
                overall_progress=100.0,
                data=payload,
            ))
            return payload

        except Exception as exc:
            self.vault.update_run_progress(run_id, status="failed", progress_stage="failed", error_text=str(exc), completed=True)
            raise

    @staticmethod
    def _compile_researcher_sections(
        run_id: str,
        topic: str,
        sa: Dict[str, Any],
        plan: Dict[str, Any],
        prisma: Dict[str, Any],
        crawl_res: Dict[str, Any],
        included: List[Dict[str, Any]],
        excluded: List[Dict[str, Any]],
        lineage: Dict[str, Any],
        abandoned_paths: List[Dict[str, Any]],
        claims: List[Dict[str, Any]],
        methods_benchmarks: List[Dict[str, Any]],
        contradictions: List[Dict[str, Any]],
        gaps: List[Dict[str, Any]],
        integrity_cards: List[Dict[str, Any]],
        audit_verdict: Dict[str, Any],
        repro_cards: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Compile clean researcher-oriented report sections linked back to Raw Vault IDs and URLs."""
        def _src_link(url: str, doi: str = "", label: str = "Source") -> str:
            u = (url or "").strip() or (f"https://doi.org/{doi}" if doi else "")
            return f"[{label}]({u})" if u.startswith(("http://", "https://")) else "`Local/No URL`"

        repro_mean = round(sum(r.get("total_score", 0) for r in repro_cards) / len(repro_cards)) if repro_cards else 0
        sections: List[Dict[str, Any]] = []

        # 1. Title & Classification
        sections.append({
            "part_num": 1,
            "id": "title",
            "title": "1. Title & Research Overview",
            "markdown": (
                f"# Deep Researcher Intelligence Vault: {topic}\n\n"
                f"- **Run ID:** `{run_id}` | **Depth Tier:** `{crawl_res.get('depth_tier', 'standard')}`\n"
                f"- **Original Prompt:** {sa.get('raw_query', topic)}\n"
                f"- **Clarified Research Focus:** {topic} — {sa.get('clarified_feeling', '')}\n"
                f"- **Full-Text Corpus Indexed:** **{crawl_res['total_pages_indexed']} parsed pages** (~{crawl_res['total_words_indexed']:,} words) across **{len(included)} included sources**\n"
                f"- **PRISMA Screening Funnel:** {prisma.get('candidates_found', 0)} found -> {prisma.get('duplicates_removed', 0)} duplicates removed -> "
                f"{prisma.get('retracted_quarantined', 0)} retracted quarantined -> {prisma.get('excluded_off_topic', 0)} off-topic excluded -> **{prisma.get('included', 0)} included**\n"
                f"- **Citation Graph Snowballing:** +{prisma.get('snowball_discovered', 0)} cited/referenced papers discovered ({prisma.get('citation_edges', 0)} edges)\n"
                f"- **Report Generated:** {datetime.now().strftime('%B %Y')}\n"
            ),
        })

        # 2. Executive Researcher Brief
        verdict = lineage.get("trajectory_verdict") or "See chronological lineage below."
        sections.append({
            "part_num": 2,
            "id": "executive-summary",
            "title": "2. Executive Researcher Brief",
            "markdown": (
                f"## 2. Executive Researcher Brief\n\n"
                f"This investigation collected and parsed **{crawl_res['total_pages_indexed']} pages** of primary literature, full-text PDFs/XML, codebases, and technical references on **{topic}**.\n\n"
                f"| Researcher Dimension | Observed Output |\n| :--- | :--- |\n"
                f"| Included / Excluded Sources | `{len(included)}` included / `{len(excluded)}` excluded |\n"
                f"| Verified Page-Anchored Claims | `{len(claims)}` extracted claims |\n"
                f"| Abandoned / Failed Paths ('Kyu Chhodi') | `{len(abandoned_paths)}` documented dead ends |\n"
                f"| Extracted Methods & Benchmarks | `{len(methods_benchmarks)}` entries |\n"
                f"| Contradictions / Divergences | `{len(contradictions)}` axes |\n"
                f"| Novel Gaps & Future Hypotheses | `{len(gaps)}` prioritized items |\n"
                f"| Mean Artifact Reproducibility | `{repro_mean}/100` |\n\n"
                f"- **Trajectory Overview:** {verdict}\n"
                f"- **Audit Verdict:** {audit_verdict.get('audit_note', '')}\n"
            ),
        })

        # 3. Researcher Questions & Scope
        rq_lines = "\n".join(f"{i}. {q}" for i, q in enumerate(plan.get("research_questions", []), 1))
        sections.append({
            "part_num": 3,
            "id": "research-questions",
            "title": "3. Research Questions & Screening Scope",
            "markdown": (
                f"## 3. Research Questions & PRISMA Screening Scope\n\n"
                f"### Investigated Questions\n{rq_lines}\n\n"
                f"### Multi-Angle Search Queries Executed\n"
                f"- **Survey / History:** `{plan.get('survey_query', '')}`\n"
                f"- **Failures / Dead Ends:** `{plan.get('failure_query', '')}`\n"
                f"- **Implementations / Datasets:** `{plan.get('implementation_query', '')}`\n"
            ),
        })

        # 4. Chronological Evolution & History ("Kisne ki, kab ki, kaha tak pahunchi")
        lin_md = "## 4. Chronological History, Pioneers & Research Trajectory\n\n"
        if lineage.get("eras"):
            lin_md += "### Paradigm Eras & Turning Points\n"
            for era in lineage["eras"]:
                refs = ", ".join(f"`[{d}]`" for d in era.get("key_doc_ids", []))
                lin_md += f"- **{era.get('era_label', 'Era')}** ({era.get('year_span', '')}): {era.get('milestone_summary', '')} {refs}\n"
            lin_md += "\n"
        if lineage.get("top_authors"):
            lin_md += "### Active Authors & Contributors in Retrieved Corpus\n"
            for a in lineage["top_authors"][:8]:
                lin_md += f"- **{a['author']}** — `{a['papers']}` paper(s), `{a['citations']:,}` total citations\n"
            lin_md += "\n"
        lin_md += "### Year-by-Year Milestone Log\n"
        for yr_blk in lineage.get("timeline", [])[:15]:
            works_str = "; ".join(f"[{w['doc_id']}] {w['title'][:55]} ({w['citation_count']} cites)" for w in yr_blk["works"][:3])
            lin_md += f"- **{yr_blk['year']}:** {works_str}\n"
        sections.append({"part_num": 4, "id": "lineage", "title": "4. Chronology & Lineage", "markdown": lin_md})

        # 5. Abandoned Paths & Dead Ends ("Kyu chhodi hai")
        dead_md = "## 5. Abandoned Approaches, Failed Hypotheses & Dead Ends ('Kyu Chhodi Hai')\n\n"
        if abandoned_paths:
            for p in abandoned_paths:
                docs_str = ", ".join(f"`[{d}]`" for d in p.get("supporting_doc_ids", []))
                dead_md += (
                    f"### [{p['path_id']}] {p['approach_name']} ({p.get('active_era', '')})\n"
                    f"- **Failure Category:** `{p.get('failure_category', '')}` | **Blocking Factors:** {p.get('blocking_factors', '')}\n"
                    f"- **Why Abandoned / Discontinued:** {p.get('why_abandoned', '')}\n"
                    f"- **Revival Potential Today:** `{p.get('revival_potential', 'LOW')}` — {p.get('revival_reason', '')}\n"
                    f"- **Supporting Sources:** {docs_str or 'Corpus inspection'}\n"
                )
                for q in p.get("evidence_quotes", [])[:2]:
                    dead_md += f"  > \"{q}\"\n"
                dead_md += "\n"
        else:
            dead_md += "No explicit discontinued approaches or retracted entries were triggered for this run.\n"
        sections.append({"part_num": 5, "id": "dead-ends", "title": "5. Dead Ends & Abandoned Paths", "markdown": dead_md})

        # 6. How It Works & Algorithms ("Kaise kaam krta hai")
        how_md = "## 6. How It Works: Mechanisms, Equations & Baselines\n\n"
        for m in methods_benchmarks[:8]:
            how_md += f"### [{m['entry_id']}] {m['algorithm_name']} (`{m['doc_id']}`)\n"
            how_md += f"- **Mechanism / How It Works:** {m.get('how_it_works') or 'See indexed source pages.'}\n"
            if m.get("datasets"):
                how_md += f"- **Datasets:** {', '.join(m['datasets'])}\n"
            if m.get("metrics"):
                how_md += f"- **Metrics:** {', '.join(m['metrics'])}\n"
            if m.get("baseline_results"):
                how_md += f"- **Observed Quantitative Figures:** {', '.join(m['baseline_results'])}\n"
            if m.get("key_equations"):
                how_md += f"- **Equations:** `{m['key_equations'][0][:160]}`\n"
            if m.get("code_url"):
                how_md += f"- **Code Repository:** [{m['code_url']}]({m['code_url']})\n"
            how_md += "\n"
        sections.append({"part_num": 6, "id": "how-it-works", "title": "6. Mechanisms & Baselines", "markdown": how_md})

        # 7. PRISMA Audit & Raw Sources Inventory
        src_md = "## 7. PRISMA Screening Funnel & Full-Text Source Vault\n\n"
        src_md += (
            f"| Document ID | Title | Year | Venue / Provider | Citations | Parsed Pages | Link |\n"
            f"| :--- | :--- | :--- | :--- | :--- | :--- | :--- |\n"
        )
        for s in included:
            t = s["title"].replace("|", "/")[:56]
            v = (s.get("venue") or s.get("source_provider") or "").replace("|", "/")[:24]
            src_md += f"| `{s['doc_id']}` | {t} | {s.get('year') or '-'} | {v} | {s.get('citation_count', 0)} | {s.get('page_count', 0)} | {_src_link(s.get('url', ''), s.get('doi', ''))} |\n"
        if excluded:
            src_md += "\n### Sample Screened-Out / Quarantined Records\n"
            for e in excluded[:10]:
                src_md += f"- `{e['doc_id']}` (`{e.get('prisma_status')}`): {e['title'][:70]} — *{e.get('exclusion_reason', '')}*\n"
        sections.append({"part_num": 7, "id": "sources-evidence", "title": "7. Raw Source Vault & PRISMA", "markdown": src_md})

        # 8. Claims & Page-Anchored Evidence Audit
        clm_md = "## 8. Verifiable Claims & Page-Anchored Evidence Ledger\n\n"
        if claims:
            for c in claims[:30]:
                q_str = f" | Metric: `{c['quantitative_metric']}`" if c.get("quantitative_metric") else ""
                s_str = f" | Sample: `{c['sample_size']}`" if c.get("sample_size") else ""
                clm_md += (
                    f"- **[{c['claim_id']}]** (`{c['doc_id']} p.{c['page_num']}`, `{c['section_type']}`, `{c['entailment_verdict']}`{q_str}{s_str}): "
                    f"{c['claim_text']} — {_src_link(c.get('source_url', ''), label='Verify Source')}\n"
                    f"  > \"{c['verbatim_quote']}\"\n"
                )
        else:
            clm_md += "No empirical claims matched extraction criteria.\n"
        sections.append({"part_num": 8, "id": "claims-audit", "title": "8. Claims & Evidence Audit", "markdown": clm_md})

        # 9. Contradictions & Threats to Validity
        ctr_md = "## 9. Empirical Contradictions & Divergence Analysis\n\n"
        for ctr in contradictions:
            ctr_md += (
                f"### [{ctr.get('contradiction_id', 'CTR')}] {ctr.get('topic_axis', topic)} (`{ctr.get('consensus_status', '')}`)\n"
                f"- **Position A ({', '.join(ctr.get('supporting_docs_a', [])) or 'Corpus A'}):** {ctr.get('position_a_summary', '')}\n"
                f"- **Position B ({', '.join(ctr.get('supporting_docs_b', [])) or 'Corpus B'}):** {ctr.get('position_b_summary', '')}\n"
                f"- **Root Divergence Driver:** {ctr.get('divergence_reason', '')}\n\n"
            )
        sections.append({"part_num": 9, "id": "contradictions", "title": "9. Contradictions & Validity", "markdown": ctr_md})

        # 10. Datasets, Benchmarks & Open Artifacts
        ds_set = sorted({ds for m in methods_benchmarks for ds in m.get("datasets", [])})
        ds_md = "## 10. Datasets, Evaluation Metrics & Open Artifacts\n\n"
        ds_md += f"- **Observed Public Datasets:** {', '.join(ds_set) if ds_set else 'None automatically tagged in abstracts/methods.'}\n"
        code_links = [(m["doc_id"], m["code_url"]) for m in methods_benchmarks if m.get("code_url")]
        if code_links:
            ds_md += "- **Code / Repository URLs Discovered:**\n"
            for did, curl in code_links[:10]:
                ds_md += f"  - `{did}`: [{curl}]({curl})\n"
        sections.append({"part_num": 10, "id": "datasets-benchmarks", "title": "10. Datasets & Benchmarks", "markdown": ds_md})

        # 11. Future Scopes, Novelty Gaps & Starter Paper Blueprint
        gap_md = "## 11. Future Scopes, Novelty Gaps & Proposed Paper Hypotheses\n\n"
        for g in gaps:
            gap_md += (
                f"### [{g['gap_id']}] {g['title']} (Priority: {g.get('priority_score', 75)}/100)\n"
                f"- **Category:** `{g.get('category', '')}` | **Evidence Scarcity:** {g.get('evidence_scarcity', '')}\n"
                f"- **Gap Observation:** {g.get('description', '')}\n"
                f"- **Testable Hypothesis:** {g.get('suggested_hypothesis', '')}\n"
                f"- **Suggested Validation Experiment:** {g.get('validation_experiment', '')}\n"
                f"- **Novelty Check Risk:** {g.get('novelty_risk', '')}\n\n"
            )
        sections.append({"part_num": 11, "id": "future-gaps", "title": "11. Future Scopes & Hypotheses", "markdown": gap_md})

        # 12-16 clean researcher appendices/references/metadata keeping 17-part indexing intact
        sections.append({
            "part_num": 12,
            "id": "limitations",
            "title": "12. Corpus Limitations",
            "markdown": f"## 12. Corpus Limitations\n\n- Search reflects open-access APIs, OA PDFs/XML, code READMEs, and web sources retrievable at execution time across `{crawl_res['total_pages_indexed']}` parsed pages (`{len(included)}` included sources). Paywalled manuscripts without OA mirrors are represented by metadata/abstracts only.\n",
        })
        sections.append({
            "part_num": 13,
            "id": "reproducibility",
            "title": "13. Artifact Reproducibility",
            "markdown": "## 13. Artifact Reproducibility\n\n" + ("\n".join(f"- `{c['doc_id']}`: **{c['total_score']}/100** (`{c['rating']}`)" for c in repro_cards[:12]) or "- No artifacts scored."),
        })
        sections.append({
            "part_num": 14,
            "id": "integrity",
            "title": "14. Integrity & Retraction Audit",
            "markdown": f"## 14. Integrity & Retraction Audit\n\n- **{audit_verdict.get('groundedness_rating')}**\n- Screened `{len(integrity_cards)}` included + `{len(excluded)}` excluded sources; `{prisma.get('retracted_quarantined', 0)}` retractions quarantined.\n",
        })
        sections.append({
            "part_num": 15,
            "id": "references",
            "title": "15. Complete Bibliography",
            "markdown": "## 15. Complete Included Bibliography\n\n" + "\n".join(
                f"- **[{s['doc_id']}]** {s['title']} ({s.get('year') or 'n.d.'}) — {', '.join(s.get('authors', [])[:3]) or 'Unspecified'} | DOI: `{s.get('doi') or 'N/A'}` | {_src_link(s.get('url', ''), s.get('doi', ''))}"
                for s in included
            ),
        })
        sections.append({
            "part_num": 16,
            "id": "exports",
            "title": "16. Citation Exports & Vault APIs",
            "markdown": (
                f"## 16. Citation Exports & Multi-Tab API Endpoints\n\n"
                f"All raw pages, PDFs, claims, and exports for this run are persisted under `run_id = {run_id}`:\n"
                f"- `GET /api/runs/{run_id}/raw-vault` (paginated raw sources + full extracted page text)\n"
                f"- `GET /api/runs/{run_id}/lineage` | `/dead-ends` | `/claims` | `/methods-benchmarks` | `/gaps-novelty`\n"
                f"- `GET /api/runs/{run_id}/export?format=bibtex|ris|markdown|json`\n"
            ),
        })
        sections.append({
            "part_num": 17,
            "id": "metadata",
            "title": "17. Run Metadata & LLM Telemetry",
            "markdown": (
                f"## 17. Run Metadata & LLM Telemetry\n\n"
                f"- **Run ID:** `{run_id}`\n"
                f"- **Total Pages Parsed:** `{crawl_res['total_pages_indexed']}`\n"
                f"- **Active AI Engines:** {', '.join(llm_manager.configured_pool_ids()) or 'Deterministic Forensic Mode'}\n"
            ),
        })
        return sections


deep_pipeline = DeepResearchPipeline()
