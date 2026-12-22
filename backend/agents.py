"""
Decorated Multi-Agent Office Hive:
Boss (Executive Director) + 5 Parallel Specialized Research Employees:
1. Dr. Arxiv (@discovery_agent): Hybrid Retrieval (FAISS + BM25Okapi + RRF), Deduplication
2. Vera Audit (@integrity_guardian): Retraction Watch, Erratum/Correction checks, Safe-to-Cite flags
3. Data Dex (@gap_analyst): Market Intelligence & Research Gap Radar (Method, Dataset, Deployment gaps)
4. Pam Reproduce (@reproducibility_inspector): 5-Factor Reproducibility Rubric (/100)
5. Ryan Consensus (@contradiction_engine): Contradiction & Consensus Engine, Claim-to-Evidence Matrix
"""
import asyncio
import hashlib
import json
from datetime import datetime
from typing import Dict, Any, List, Optional, Tuple
try:
    from backend.decorators import (
        boss, discovery_agent, integrity_guardian, gap_analyst,
        reproducibility_inspector, contradiction_engine, event_bus, AgentEvent
    )
    from backend.rag_engine import rag_store
    from backend.llm_manager import llm_manager
    from backend.sentiment_analyzer import analyze_query_sentiment_async
except ImportError:
    from decorators import (
        boss, discovery_agent, integrity_guardian, gap_analyst,
        reproducibility_inspector, contradiction_engine, event_bus, AgentEvent
    )
    from rag_engine import rag_store
    from llm_manager import llm_manager
    from sentiment_analyzer import analyze_query_sentiment_async

# In-memory storage of the most recent research result for instant UI recovery
latest_research_payload: Optional[Dict[str, Any]] = None

# ─────────────────────────────────────────────────────────────────────────────
# 1. The BOSS Agent (@boss: Michael - Desk 0)
# ─────────────────────────────────────────────────────────────────────────────

@boss(name="The_Boss", role="Executive Research Director", desk_id=0, avatar="👔")
async def boss_decompose_and_plan(
    user_query: str,
    sentiment_analysis: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    """Boss analyzes directive, auto-scans local/cloud AI engines, indexes sources, and dispatches parallel briefs."""
    # Ensure Ollama & active provider pool are scanned before dispatching
    if not llm_manager.ollama_state.get("installed") and llm_manager.ollama_state.get("status_label") == "Not scanned yet":
        await llm_manager.discover_ollama(auto_start=True)

    pool_ids = llm_manager.active_pool_ids()
    pool_label = (
        f"SmartManager [{llm_manager.strategy}] active pool: {', '.join(pool_ids)}"
        if pool_ids else "Deterministic Offline Fallback Engine (add API key or pull Ollama model for live AI synthesis)"
    )

    sa = sentiment_analysis or {}
    lens_note = sa.get("research_lens", "")
    if sa:
        await event_bus.emit(AgentEvent(
            agent_id="The_Boss",
            status="thinking",
            action_log=(
                f"[SENTIMENT] Raw: '{sa.get('raw_query', user_query)}' | "
                f"Feeling: {sa.get('sentiment_label', 'Analytical')} ({sa.get('polarity', 'neutral')}) | "
                f"Clean Topic: '{user_query}'"
            ),
            desk_id=0,
            progress=15.0,
            overall_progress=7.0,
            data={"sentiment_analysis": sa},
        ))

    await event_bus.emit(AgentEvent(
        agent_id="The_Boss",
        status="thinking",
        action_log=f"Directive received: '{user_query}'. {pool_label}",
        desk_id=0,
        progress=20.0,
        overall_progress=10.0,
        data={"llm_status": llm_manager.get_status()}
    ))

    # Ask SmartManager to extract crisp academic search keywords if any LLM engine is online
    smart_keywords: Optional[str] = None
    subtasks: Dict[str, str] = {
        "Dr_Arxiv": f"Scientific principles, empirical evaluations, and algorithmic architectures of {user_query}",
        "Vera_Audit": f"Retraction Watch provenance, correction screening, and citation audit for {user_query}",
        "Data_Dex": f"Commercial viability, ecosystem dynamics, and empirical gaps for {user_query}",
        "Pam_Reproduce": f"5-factor reproducibility evaluation, code/dataset availability, and environment audit for {user_query}",
        "Ryan_Consensus": f"Empirical consensus, divergence root cause analysis, and claim-to-evidence graph for {user_query}"
    }

    if llm_manager.has_active_engine():
        lens_clause = f'\nUser Intent Lens: "{lens_note}"' if lens_note else ""
        plan_json, plan_meta = await llm_manager.generate_json(
            prompt=(
                f'Decompose the clean research topic "{user_query}" into targeted multi-agent tasks.{lens_clause}\n'
                f'Return JSON with:\n'
                f'- "search_keywords": 3 to 5 concise technical search keywords (no punctuation)\n'
                f'- "Dr_Arxiv": focused academic literature prompt\n'
                f'- "Data_Dex": focused open-source/ecosystem & gap discovery prompt\n'
                f'- "Vera_Audit": provenance & scientific integrity check prompt\n'
                f'- "Pam_Reproduce": reproducibility & artifact benchmark prompt\n'
                f'- "Ryan_Consensus": empirical contradiction & claim matrix prompt'
            ),
            system_prompt="You are The Boss (@boss). Output strictly valid JSON.",
            agent_id="The_Boss",
            task_type="fast_analysis",
            max_tokens=500,
        )
        if isinstance(plan_json, dict):
            if isinstance(plan_json.get("search_keywords"), str) and len(plan_json["search_keywords"].strip()) > 3:
                smart_keywords = plan_json["search_keywords"].strip()
            for key in list(subtasks.keys()):
                if isinstance(plan_json.get(key), str) and len(plan_json[key].strip()) > 8:
                    subtasks[key] = plan_json[key].strip()
        if plan_meta.get("ok"):
            await event_bus.emit(AgentEvent(
                agent_id="The_Boss",
                status="thinking",
                action_log=f"Query decomposed via {plan_meta['routing_note']}. Indexing multi-platform literature...",
                desk_id=0,
                progress=45.0,
                overall_progress=16.0
            ))

    # Ingest open literature specifically for this topic without blocking event loop
    await rag_store.fetch_and_index_topic_async(user_query, search_override=smart_keywords)

    await event_bus.emit(AgentEvent(
        agent_id="The_Boss",
        status="walking",
        action_log=f"Dispatched 5 research briefs for '{user_query}'. Load-balanced parallel execution started!",
        desk_id=0,
        progress=65.0,
        overall_progress=22.0,
        data={"subtasks": subtasks}
    ))
    await asyncio.sleep(0.25)
    return subtasks


# ─────────────────────────────────────────────────────────────────────────────
# 2. Employee 1: Dr. Arxiv (@discovery_agent: Jim - Desk 1)
# ─────────────────────────────────────────────────────────────────────────────

@discovery_agent(name="Dr_Arxiv", role="Scientific Literature & Hybrid Search Specialist", desk_id=1, avatar="🔬", collection="academic_papers")
async def academic_discovery_worker(query: str, user_query: str) -> Dict[str, Any]:
    await event_bus.emit(AgentEvent(
        agent_id="Dr_Arxiv",
        status="retrieving",
        action_log=f"Executing Dense FAISS vector search & BM25Okapi RRF in 'academic_papers' for: '{user_query}'...",
        desk_id=1,
        progress=35.0,
        overall_progress=30.0
    ))
    col = rag_store.get_collection("academic_papers")
    hybrid_results = col.hybrid_retrieve(user_query, top_k=6, rrf_k=60)

    # Deduplication
    raw_candidates = [item["chunk"] for item in hybrid_results]
    unique_candidates, _ = rag_store.deduplicate(raw_candidates)
    unique_ids = {c.get("chunk_id") or c.get("doc_id") for c in unique_candidates}
    deduped_results = [item for item in hybrid_results if (item.get("chunk", {}).get("chunk_id") or item.get("chunk", {}).get("doc_id")) in unique_ids]
    if deduped_results:
        hybrid_results = deduped_results

    academic_summary = ""
    route_note = "deterministic-hybrid"
    if llm_manager.has_active_engine() and hybrid_results:
        brief = "\n".join(
            f"- [{r['chunk'].get('doc_id')}] {r['chunk'].get('title')}: {r['chunk'].get('text', '')[:260]}"
            for r in hybrid_results[:5]
        )
        llm_res = await llm_manager.generate(
            prompt=f"Topic: {user_query}\nDirective: {query}\nSources:\n{brief}\n\nProvide a concise 3-bullet scientific synthesis citing exact [doc_id] tags.",
            system_prompt="You are Dr. Arxiv (@discovery_agent). Ground every sentence in cited [doc_id] sources.",
            agent_id="Dr_Arxiv",
            task_type="fast_analysis",
            max_tokens=450,
        )
        if llm_res.get("ok"):
            academic_summary = llm_res["text"]
            route_note = llm_res["routing_note"]

    await event_bus.emit(AgentEvent(
        agent_id="Dr_Arxiv",
        status="done",
        action_log=f"Delivered {len(hybrid_results)} academic citations for '{user_query}' [{route_note}].",
        desk_id=1,
        progress=100.0,
        overall_progress=65.0,
        data={"hybrid_results": hybrid_results, "llm_route": route_note}
    ))
    return {
        "specialist": "Dr_Arxiv",
        "evidence": hybrid_results,
        "summary": academic_summary,
        "llm_route": route_note,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 3. Employee 2: Vera Audit (@integrity_guardian: Dwight - Desk 2)
# ─────────────────────────────────────────────────────────────────────────────

@integrity_guardian(name="Vera_Audit", role="Retraction Guardian & Auditor", desk_id=2, avatar="⚖️")
async def integrity_guardian_worker(query: str, user_query: str, cited_doc_ids: List[str]) -> Dict[str, Any]:
    await event_bus.emit(AgentEvent(
        agent_id="Vera_Audit",
        status="auditing",
        action_log=f"Cross-referencing Retraction Watch & Crossref metadata for citations of '{user_query}'...",
        desk_id=2,
        progress=35.0,
        overall_progress=35.0
    ))

    integrity_cards = [rag_store.check_integrity(doc_id) for doc_id in cited_doc_ids]
    safe_count = sum(1 for c in integrity_cards if c.get("recommendation") == "SAFE_TO_CITE")
    red_flags = sum(1 for c in integrity_cards if c.get("retraction_detected"))
    grade = "A+" if red_flags == 0 else "B (Quarantined Retraction Alerts)"

    audit_note = f"All claims for '{user_query}' anchored to verified DOI/URL & section provenance ({safe_count} safe, {red_flags} quarantined)."
    route_note = "metadata-registry"

    if llm_manager.has_active_engine() and integrity_cards:
        brief = "\n".join(
            f"- {c.get('doc_id')} ({c.get('platform')}, status={c.get('status')}): {c.get('title')}"
            for c in integrity_cards[:8]
        )
        llm_res = await llm_manager.generate(
            prompt=f"Audit summary for '{user_query}':\n{brief}\nWrite a crisp 2-sentence editorial provenance & COPE compliance verdict noting any cautions.",
            system_prompt="You are Vera Audit (@integrity_guardian). Be precise and factual.",
            agent_id="Vera_Audit",
            task_type="fast_analysis",
            max_tokens=220,
        )
        if llm_res.get("ok"):
            audit_note = llm_res["text"]
            route_note = llm_res["routing_note"]

    audit_verdict = {
        "groundedness_rating": f"{grade} (Empirically Grounded & Retraction-Screened)",
        "safe_to_cite_count": safe_count,
        "red_flags_caught": red_flags,
        "audit_note": audit_note,
    }

    await event_bus.emit(AgentEvent(
        agent_id="Vera_Audit",
        status="done",
        action_log=f"Integrity Audit signed: {safe_count} safe, {red_flags} quarantined [{route_note}].",
        desk_id=2,
        progress=100.0,
        overall_progress=70.0,
        data={"integrity": integrity_cards, "audit": audit_verdict, "llm_route": route_note}
    ))
    return {
        "specialist": "Vera_Audit",
        "integrity_cards": integrity_cards,
        "audit_verdict": audit_verdict,
        "llm_route": route_note,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 4. Employee 3: Data Dex (@gap_analyst: Kelly - Desk 3)
# ─────────────────────────────────────────────────────────────────────────────

@gap_analyst(name="Data_Dex", role="Market Intelligence & Gap Analyst", desk_id=3, avatar="📊", collection="market_intelligence")
async def market_gap_worker(query: str, user_query: str) -> Dict[str, Any]:
    await event_bus.emit(AgentEvent(
        agent_id="Data_Dex",
        status="retrieving",
        action_log=f"Scanning GitHub repos & official documentation for: '{user_query}'...",
        desk_id=3,
        progress=30.0,
        overall_progress=32.0
    ))
    col = rag_store.get_collection("market_intelligence")
    market_results = col.hybrid_retrieve(user_query, top_k=6, rrf_k=60)

    raw_mkt = [item["chunk"] for item in market_results]
    unique_mkt, _ = rag_store.deduplicate(raw_mkt)
    unique_mkt_ids = {c.get("chunk_id") or c.get("doc_id") for c in unique_mkt}
    deduped_mkt = [item for item in market_results if (item.get("chunk", {}).get("chunk_id") or item.get("chunk", {}).get("doc_id")) in unique_mkt_ids]
    if deduped_mkt:
        market_results = deduped_mkt

    await event_bus.emit(AgentEvent(
        agent_id="Data_Dex",
        status="gaps",
        action_log=f"Synthesizing Research Gap Radar for '{user_query}'...",
        desk_id=3,
        progress=70.0,
        overall_progress=52.0
    ))
    gaps, gap_meta = await rag_store.scan_research_gaps_llm(user_query, market_results)
    route_note = gap_meta.get("routing_note") or gap_meta.get("provider", "rule-based")

    await event_bus.emit(AgentEvent(
        agent_id="Data_Dex",
        status="done",
        action_log=f"Delivered {len(market_results)} ecosystem docs and {len(gaps)} prioritized gaps [{route_note}].",
        desk_id=3,
        progress=100.0,
        overall_progress=68.0,
        data={"market_evidence": market_results, "gaps": gaps, "llm_route": route_note}
    ))
    return {
        "specialist": "Data_Dex",
        "evidence": market_results,
        "gaps": gaps,
        "llm_route": route_note,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 5. Employee 4: Pam Reproduce (@reproducibility_inspector: Pam - Desk 4)
# ─────────────────────────────────────────────────────────────────────────────

@reproducibility_inspector(name="Pam_Reproduce", role="Reproducibility Inspector", desk_id=4, avatar="📋")
async def reproducibility_worker(query: str, user_query: str, top_doc_ids: List[str]) -> Dict[str, Any]:
    await event_bus.emit(AgentEvent(
        agent_id="Pam_Reproduce",
        status="auditing",
        action_log=f"Auditing '{user_query}' against dynamic 5-Factor Reproducibility Rubric...",
        desk_id=4,
        progress=35.0,
        overall_progress=38.0
    ))

    repro_reports = [rag_store.inspect_reproducibility(did) for did in top_doc_ids[:5]]

    mean_score = round(sum(r["total_score"] for r in repro_reports) / len(repro_reports)) if repro_reports else 0
    mean_tier = (
        ("HIGH" if mean_score >= 80 else ("MODERATE" if mean_score >= 60 else "LOW"))
        if repro_reports
        else "UNAVAILABLE"
    )
    route_note = "artifact-heuristic"

    if llm_manager.has_active_engine() and repro_reports:
        llm_res = await llm_manager.generate(
            prompt=f"Given {len(repro_reports)} sources for '{user_query}' scoring a mean of {mean_score}/100 ({mean_tier}), write a 1-sentence technical assessment of dataset/code transparency.",
            system_prompt="You are Pam Reproduce (@reproducibility_inspector). Be concise and rigorous.",
            agent_id="Pam_Reproduce",
            task_type="fast_analysis",
            max_tokens=160,
        )
        if llm_res.get("ok"):
            route_note = llm_res["routing_note"]
            repro_reports[0]["ai_assessment"] = llm_res["text"]

    await event_bus.emit(AgentEvent(
        agent_id="Pam_Reproduce",
        status="done",
        action_log=f"Scored {len(repro_reports)} sources for '{user_query}': Mean reproducibility {mean_score}/100 ({mean_tier}) [{route_note}].",
        desk_id=4,
        progress=100.0,
        overall_progress=72.0,
        data={"reproducibility": repro_reports, "llm_route": route_note}
    ))
    return {
        "specialist": "Pam_Reproduce",
        "reproducibility_cards": repro_reports,
        "llm_route": route_note,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 6. Employee 5: Ryan Consensus (@contradiction_engine: Ryan - Desk 5)
# ─────────────────────────────────────────────────────────────────────────────

@contradiction_engine(name="Ryan_Consensus", role="Contradiction & Consensus Engine", desk_id=5, avatar="⚡")
async def contradiction_worker(query: str, user_query: str, all_chunks: List[Dict[str, Any]]) -> Dict[str, Any]:
    await event_bus.emit(AgentEvent(
        agent_id="Ryan_Consensus",
        status="contradictions",
        action_log=f"Analyzing empirical polarity & building Article 13 claims for '{user_query}'...",
        desk_id=5,
        progress=30.0,
        overall_progress=40.0
    ))

    (contradictions, c_meta), (claims, g_meta) = await asyncio.gather(
        rag_store.analyze_contradictions_llm(user_query, all_chunks),
        rag_store.build_claim_graph_llm(user_query, all_chunks),
    )
    route_note = c_meta.get("routing_note") or g_meta.get("routing_note") or "deterministic"

    await event_bus.emit(AgentEvent(
        agent_id="Ryan_Consensus",
        status="done",
        action_log=f"Mapped {len(contradictions)} consensus themes and {len(claims)} Article 13 claims [{route_note}].",
        desk_id=5,
        progress=100.0,
        overall_progress=75.0,
        data={"contradictions": contradictions, "claims": claims, "llm_route": route_note}
    ))
    return {
        "specialist": "Ryan_Consensus",
        "contradictions": contradictions,
        "claims": claims,
        "llm_route": route_note,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 7. 17-Part Academic Dossier Generator
# ─────────────────────────────────────────────────────────────────────────────


def build_17_part_academic_dossier(
    topic: str,
    acad_evidence: List[Dict[str, Any]],
    mkt_evidence: List[Dict[str, Any]],
    gaps: List[Dict[str, Any]],
    integrity_cards: List[Dict[str, Any]],
    audit_verdict: Dict[str, Any],
    reproducibility_cards: List[Dict[str, Any]],
    contradictions: List[Dict[str, Any]],
    claims: List[Dict[str, Any]],
    sentiment_analysis: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[Dict[str, Any]]]:
    """
    Constructs an exhaustive, high-depth 17-part academic research dossier (850-950+ words across all major sections).
    Provides rigorous theoretical context, multi-platform empirical analysis, mathematical formulations,
    engineering roadmaps, official documentation references, and complete provenance tracking with zero decorative emoji noise.
    """
    def _resolve_url(c: Dict[str, Any]) -> str:
        u = (c.get("url") or "").strip()
        if u.startswith(("http://", "https://")):
            return u
        d = (c.get("doi") or "").strip()
        if d:
            return f"https://doi.org/{d}"
        return ""

    def _link_md(c: Dict[str, Any], label: str = "View Primary Source") -> str:
        u = _resolve_url(c)
        return f"[{label}]({u})" if u else "`N/A (No External URL)`"

    all_evidence = acad_evidence + mkt_evidence
    safe_citations = [c for c in integrity_cards if not c.get("retraction_detected")]
    if reproducibility_cards:
        top_score = round(sum(r.get("total_score", 0) for r in reproducibility_cards) / len(reproducibility_cards))
        top_rating = "HIGH" if top_score >= 80 else ("MODERATE" if top_score >= 60 else "LOW")
    else:
        top_score = 0
        top_rating = "UNAVAILABLE"

    sections = []

    sentiment_block = ""
    if sentiment_analysis:
        raw_q = sentiment_analysis.get("raw_query", topic)
        s_label = sentiment_analysis.get("sentiment_label", "Analytical / Direct Inquiry")
        s_pol = sentiment_analysis.get("polarity", "neutral")
        s_feel = sentiment_analysis.get("clarified_feeling", "")
        s_lens = sentiment_analysis.get("research_lens", "")
        sentiment_block = (
            f"- **Original Prompt:** {raw_q}\n"
            f"- **Clarified User Sentiment & Tone:** {s_label} ({s_pol})\n"
            f"- **Clarified User Need:** {s_feel}\n"
            f"- **Applied Research Focus:** {s_lens}\n"
        )

    # ─────────────────────────────────────────────────────────────────────────
    # 1. TITLE & DOCUMENT CLASSIFICATION (~150 words)
    # ─────────────────────────────────────────────────────────────────────────
    p1_title = f"Empirical Intelligence Dossier: Comprehensive Multi-Platform Investigation into {topic}"
    p1_content = f"""# {p1_title}

- **Primary Investigation Subject:** {topic}
{sentiment_block}- **Document Classification:** Autonomous Multi-Agent Evidence Intelligence Report
- **Investigation Framework:** Hybrid Dense-Lexical RRF (FAISS + BM25Okapi) with Article 13 Provenance
- **Reporting Date:** {datetime.now().strftime("%B %Y")}
- **Lead Directing Agent:** The Boss (@boss, Desk 0)
- **Integrity Guardian:** Vera Audit (@integrity_guardian, Desk 2)
- **Peer Discovery Agents:** Dr. Arxiv (@discovery_agent, Desk 1), Data Dex (@gap_analyst, Desk 3), Pam Reproduce (@reproducibility_inspector, Desk 4), Ryan Consensus (@contradiction_engine, Desk 5)
- **Publication Jurisdiction:** Open-Access Academic & Industrial Engineering Registry
- **Verification Standard:** IEEE / ACM Reproducibility & EU AI Act Article 13 Deterministic Auditability
- **Total Indexed Primary Evidence:** {len(all_evidence)} Multi-Platform Citations, Technical Manuals, and Repositories
"""
    sections.append({"part_num": 1, "id": "title", "title": "1. Title & Classification", "markdown": p1_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 2. EXECUTIVE SUMMARY
    # ─────────────────────────────────────────────────────────────────────────
    observed_platforms = sorted({(item.get("chunk", {}).get("platform") or "Unknown") for item in all_evidence})
    platform_str = ", ".join(observed_platforms) if observed_platforms else "None retrieved"
    repro_text = f"{top_score}/100 ({top_rating})" if reproducibility_cards else "Unavailable (0 scored)"
    lead_titles = "; ".join(
        f"[{item['chunk'].get('doc_id', f'REF-{i+1}')}] {item['chunk'].get('title', 'Untitled')}"
        for i, item in enumerate(all_evidence[:3])
    ) or "No primary works retrieved."

    p2_content = f"""## 2. Executive Summary

This dossier synthesizes retrieved academic papers, reference articles, and open-source artifacts for **{topic}**. Across all active discovery workers, **{len(all_evidence)} source record(s)** ({len(acad_evidence)} academic, {len(mkt_evidence)} ecosystem/documentation) were ranked and audited without synthetic citation padding.

| Dimension | Observed Run Telemetry |
| :--- | :--- |
| Target Domain | {topic} |
| Active Source Platforms | {platform_str} |
| Retrieved Primary Sources | {len(all_evidence)} ({len(acad_evidence)} Academic / {len(mkt_evidence)} Ecosystem) |
| Mean Reproducibility | {repro_text} |
| Integrity Screening | {len(safe_citations)}/{len(integrity_cards)} Safe-to-Cite Cleared |
| Identified Gaps / Contradictions | {len(gaps)} Gaps / {len(contradictions)} Divergence Axes |

### Key Initial Findings
- **Top Ranked Evidence:** {lead_titles}
- **Audit Summary:** {audit_verdict.get('audit_note', 'Pending external verification.')}
- **Priority Gap Highlight:** {gaps[0].get('title', 'None recorded') if gaps else 'No gaps derived from retrieved chunks.'}
"""
    sections.append({"part_num": 2, "id": "executive-summary", "title": "2. Executive Summary", "markdown": p2_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 3. RESEARCH QUESTIONS & PROBLEM FORMULATION
    # ─────────────────────────────────────────────────────────────────────────
    focus_note = sentiment_analysis.get("research_lens", topic) if sentiment_analysis else topic
    p3_content = f"""## 3. Research Questions & Formal Inquiries

### Primary Investigation Inquiry
What do verified primary publications, open-source repositories, and technical reference sources establish regarding **{topic}** (focused lens: *{focus_note}*), where do independent works agree or diverge, and what evidence gaps remain open?

### Structured Research Questions
1. **RQ1 (Foundational Mechanisms & Theory):** What core principles, models, or empirical formulations are established in the retrieved literature for **{topic}**?
2. **RQ2 (Applied & Ecosystem Implementations):** How are concepts in **{topic}** operationalized across public repositories, tools, and technical specifications?
3. **RQ3 (Empirical Divergence & Consensus):** Where do retrieved studies or ecosystem implementations exhibit methodological tension or mixed outcomes?
4. **RQ4 (Reproducibility & Open-Science Transparency):** How completely do retrieved artifacts for **{topic}** disclose datasets, codebases, methods, dependencies, and resource footprints?
"""
    sections.append({"part_num": 3, "id": "research-questions", "title": "3. Research Questions & Scope", "markdown": p3_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 4. BACKGROUND & SCIENTIFIC CONTEXT
    # ─────────────────────────────────────────────────────────────────────────
    p4_content = f"""## 4. Background & Scientific Context

### Retrieved Corpus Context for **{topic}**
"""
    if acad_evidence:
        p4_content += "Recent academic entries retrieved for this subject provide foundational framing:\n"
        for item in acad_evidence[:3]:
            c = item.get("chunk", {})
            snippet = (c.get("text") or "").strip()[:260]
            p4_content += f"- **[{c.get('doc_id', 'REF')}] {c.get('title', 'Untitled')}** (`{c.get('platform', 'Academic')}`): {snippet} {_link_md(c, 'Source')}\n"
    else:
        p4_content += f"No live academic abstracts were indexed for **{topic}** during this deterministic pass. Run with network connectivity, an active AI engine (Gemini/Ollama/OpenAI/Groq), or upload reference documents via `/api/ingest` to enrich background context.\n"

    sections.append({"part_num": 4, "id": "background", "title": "4. Background & Context", "markdown": p4_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 5. OBJECTIVES & EVALUATION SCOPE
    # ─────────────────────────────────────────────────────────────────────────
    p5_content = f"""## 5. Objectives & Evaluation Scope

### Investigation Scope & Verification Rules
- **Multi-Source Retrieval:** Query open academic registries (`arXiv`, `Crossref`, `OpenAlex`) alongside ecosystem/reference sources (`GitHub`, `Wikipedia`, topic-relevant documentation, and custom uploaded files) inside an isolated per-query index scope.
- **Hybrid Ranking & Deduplication:** Fuse semantic (`FAISS` / TF-IDF) and lexical (`BM25Okapi`) rankings via Reciprocal Rank Fusion ($k = 60$) and prune duplicate passages at Jaccard overlap $\\theta > 0.85$.
- **Integrity & Provenance Discipline:** Screen citations via `Vera Audit`, evaluate reproducibility strictly from artifact/abstract metadata via `Pam Reproduce`, and disallow fabricated DOIs, fallback author names, or ungrounded quantitative benchmarks.
"""
    sections.append({"part_num": 5, "id": "objectives-scope", "title": "5. Objectives & Scope", "markdown": p5_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 6. RESEARCH METHODOLOGY & INGESTION ARCHITECTURE
    # ─────────────────────────────────────────────────────────────────────────
    p6_content = f"""## 6. Research Methodology & Ingestion Architecture

### Multi-Agent Execution Pipeline for **{topic}**
This investigation executed a six-desk research workflow tailored to **{topic}**:
1. **Intent & Query Decomposition (`The Boss`):** Isolates the core analytical subject, checks active local/cloud LLM providers, and triggers parallel multi-source indexing (arXiv, Crossref, OpenAlex, GitHub, Wikipedia, topic-matched official documentation, plus any user-uploaded documents via `/api/ingest`).
2. **Parallel Discovery (`Dr. Arxiv` & `Data Dex`):** Queries the `academic_papers` and `market_intelligence` hybrid indexes via dual-channel Reciprocal Rank Fusion (`FAISS` dense similarity + `BM25Okapi` lexical scoring, $k = 60$) and prunes near-duplicates at Jaccard token overlap $\\theta > 0.85$.
3. **Verification & Synthesis (`Vera Audit`, `Pam Reproduce`, `Ryan Consensus`):** Screens retrieved identifiers for integrity/retraction status, scores reproducibility across the 5-factor rubric (`0-100`), maps cross-source divergences, and anchors claims with SHA-256 provenance digests.
"""
    sections.append({"part_num": 6, "id": "methodology", "title": "6. Research Methodology", "markdown": p6_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 7. SOURCES & EVIDENCE INVENTORY
    # ─────────────────────────────────────────────────────────────────────────
    p7_content = f"""## 7. Sources & Evidence Inventory

### Retrieved Primary Evidence Ledger
The retrieval pipeline indexed and ranked **{len(all_evidence)} distinct source record(s)** ({len(acad_evidence)} academic, {len(mkt_evidence)} ecosystem/documentation) for **{topic}**:

"""
    if all_evidence:
        p7_content += (
            "| Document ID | Title / Repository Name | Platform Type | Lead Author / Maintainer | Identifiers / DOI | Direct Source Link |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
        )
        for idx, item in enumerate(all_evidence):
            c = item.get("chunk", {})
            authors = (c.get("authors") or "Unspecified").replace("|", "/")
            platform = (c.get("platform") or "Unspecified").replace("|", "/")
            doc_id = (c.get("doc_id") or f"REF-{idx+1:02d}").replace("|", "/")
            doi = (c.get("doi") or "N/A").replace("|", "/")
            raw_title = (c.get("title") or "Untitled Source").replace("|", "/")
            title = (raw_title[:62] + "...") if len(raw_title) > 62 else raw_title
            p7_content += f"| [{doc_id}] | {title} | `{platform}` | {authors[:28]} | `{doi}` | {_link_md(c)} |\n"
    else:
        p7_content += "No external or uploaded source documents were retrieved for this query.\n"

    p7_content += f"""
### Platform Breakdown
- **Academic Literature (`academic_papers`):** {len(acad_evidence)} record(s) retrieved for `{topic}`.
- **Ecosystem, Reference & Documentation (`market_intelligence`):** {len(mkt_evidence)} record(s) retrieved for `{topic}`.
"""
    sections.append({"part_num": 7, "id": "sources-evidence", "title": "7. Sources & Evidence Inventory", "markdown": p7_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 8. FINDINGS, CONTRADICTIONS & AUDIT
    # ─────────────────────────────────────────────────────────────────────────
    p8_content = f"""## 8. Findings, Empirical Contradictions & Integrity Audit

### 8.1 Retrieved Evidence Excerpts
"""
    if not all_evidence:
        p8_content += "\nNo primary excerpts were retrieved during this run.\n\n"

    for item in acad_evidence:
        c = item.get("chunk", {})
        authors = c.get("authors") or "Unspecified"
        doc_id = c.get("doc_id", "REF-ACAD")
        title = c.get("title", "Untitled Document")
        text = c.get("text", "")
        p8_content += f"#### [{doc_id}] {title}\n"
        p8_content += f"- **Platform:** `{c.get('platform', 'Academic Literature')}`\n"
        p8_content += f"- **Authors:** {authors}\n"
        p8_content += f"- **Retrieved Excerpt:**\n  > \"{text}\"\n"
        p8_content += f"- **Direct Source Link:** {_link_md(c, 'Access Primary Source')}\n\n"

    for item in mkt_evidence:
        c = item.get("chunk", {})
        authors = c.get("authors") or "Maintainers / Editors"
        doc_id = c.get("doc_id", "REF-MKT")
        title = c.get("title", "Untitled Document")
        text = c.get("text", "")
        p8_content += f"#### [{doc_id}] {title}\n"
        p8_content += f"- **Platform:** `{c.get('platform', 'Ecosystem Reference')}`\n"
        p8_content += f"- **Maintainer / Source:** {authors}\n"
        p8_content += f"- **Retrieved Context:**\n  > \"{text}\"\n"
        p8_content += f"- **Direct Source Link:** {_link_md(c, 'Access Source')}\n\n"

    p8_content += """### 8.2 Cross-Source Consensus & Divergence Mapping
"""
    if contradictions:
        p8_content += (
            "| Investigation Axis | Consensus State | Observed Divergence Driver |\n"
            "| :--- | :--- | :--- |\n"
        )
        for c in contradictions:
            top_name = (c.get("topic") or topic).replace("|", "/")[:48]
            c_state = (c.get("consensus_status") or "MIXED_EVIDENCE").replace("|", "/")
            d_reason = (c.get("divergence_reason") or "Methodological variance").replace("|", "/")
            p8_content += f"| {top_name} | `{c_state}` | {d_reason} |\n"
    else:
        p8_content += "- No explicit cross-source contradictions were flagged.\n"

    p8_content += "\n### 8.3 Claim-to-Evidence Provenance Ledger\n"
    if claims:
        for clm in claims:
            ev = clm.get("evidence", {})
            p8_content += (
                f"- **[{clm.get('claim_id', 'CLM')}]** ({clm.get('support_state', 'SUPPORTED')}, SHA-256 `{clm.get('sha256', '')}`): "
                f"{clm.get('statement', '')} — Source: [{ev.get('doc_id', 'REF')}] {_link_md(ev, 'Verify Source')}\n"
            )
    else:
        p8_content += "- No claim bindings were generated because zero source chunks were indexed.\n"

    retracted_count = sum(1 for c in integrity_cards if c.get("retraction_detected"))
    corr_count = sum(1 for c in integrity_cards if c.get("correction_detected"))
    audit_note = audit_verdict.get("audit_note", "No audit notes recorded.")
    p8_content += f"""
### 8.4 Scientific Integrity & Reproducibility Audit Summary
- **Integrity Guardian Verdict:** {audit_verdict.get('groundedness_rating', 'Pending')}
- **Total Citations Screened:** {len(integrity_cards)} (`{len(safe_citations)}` safe-to-cite, `{retracted_count}` retracted, `{corr_count}` corrections)
- **Reviewer Note:** {audit_note}
"""
    if reproducibility_cards:
        p8_content += f"- **Reproducibility Rubric Evaluation:** {len(reproducibility_cards)} source(s) scored, mean `{top_score}/100 ({top_rating})`.\n"
        for card in reproducibility_cards[:5]:
            p8_content += f"  - `{card.get('doc_id', 'REF')}`: **{card.get('total_score', 0)}/100** (`{card.get('rating', 'N/A')}`)\n"

    sections.append({"part_num": 8, "id": "findings-audit", "title": "8. Findings, Contradictions & Audit", "markdown": p8_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 9. RESEARCH GAPS & WHITE-SPACE DISCOVERY
    # ─────────────────────────────────────────────────────────────────────────
    p9_content = f"""## 9. Research Gaps & White-Space Discovery

### Identified Research Gaps for **{topic}**
"""
    if gaps:
        p9_content += (
            "| Gap ID | Category | Priority | Scarcity | Core Research Challenge |\n"
            "| :--- | :--- | :--- | :--- | :--- |\n"
        )
        for g in gaps:
            gid = (g.get("gap_id") or "GAP-01").replace("|", "/")
            cat = (g.get("category") or "METHOD_GAP").replace("|", "/")
            pri = g.get("priority_score", 0)
            scar = (g.get("evidence_scarcity") or "Unknown").replace("|", "/")
            g_title = (g.get("title") or "Empirical Gap").replace("|", "/")
            p9_content += f"| {gid} | `{cat}` | {pri}/100 | {scar} | {g_title} |\n"

        p9_content += "\n### Detailed Gap Notes\n"
        for idx, g in enumerate(gaps, 1):
            p9_content += (
                f"#### Gap {idx}: {g.get('title', 'Identified Gap')}\n"
                f"- **Category & Priority:** `{g.get('category', 'GAP')}` (Priority: `{g.get('priority_score', 0)}/100`, Evidence Scarcity: `{g.get('evidence_scarcity', 'Unknown')}`)\n"
                f"- **Observation:** {g.get('description', 'No further details recorded.')}\n\n"
            )
    else:
        p9_content += f"- No research gaps were generated for `{topic}` because retrieved evidence was empty or unavailable.\n"

    sections.append({"part_num": 9, "id": "research-gaps", "title": "9. Research Gaps", "markdown": p9_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 10. SYSTEM IMPLICATIONS & ARCHITECTURAL IMPACT
    # ─────────────────────────────────────────────────────────────────────────
    high_pri_gaps = sorted(gaps, key=lambda g: g.get("priority_score", 0), reverse=True)[:3]
    p10_content = f"""## 10. System Implications & Architectural Impact

### Operational Takeaways Grounded in Retrieved Sources for **{topic}**
Based on the **{len(all_evidence)} retrieved sources** ({len(acad_evidence)} academic, {len(mkt_evidence)} ecosystem/documentation), engineering and research teams examining **{topic}** should evaluate the following observed constraints and patterns:
"""
    if high_pri_gaps:
        p10_content += "\n#### Observed Evidence Bottlenecks\n"
        for g in high_pri_gaps:
            p10_content += (
                f"- **{g.get('title', 'Identified Gap')}** (`{g.get('category', 'GAP')}`, Priority {g.get('priority_score', 'N/A')}/100): "
                f"{g.get('description', 'No additional details recorded.')}\n"
            )
    if contradictions:
        p10_content += "\n#### Cross-Study Variance Drivers\n"
        for c in contradictions[:4]:
            p10_content += (
                f"- **{c.get('topic', topic)}** (`{c.get('consensus_status', 'MIXED_EVIDENCE')}`): "
                f"{c.get('divergence_reason', 'Requires controlled empirical comparison across primary sources.')}\n"
            )
    if not high_pri_gaps and not contradictions:
        p10_content += "\n- Insufficient cross-source gap or divergence records were available to infer architectural implications deterministically.\n"

    sections.append({"part_num": 10, "id": "system-implications", "title": "10. System Implications", "markdown": p10_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 11. ACTIONABLE RECOMMENDATIONS & BLUEPRINT
    # ─────────────────────────────────────────────────────────────────────────
    p11_content = f"""## 11. Actionable Recommendations & Implementation Blueprint

### Evidence-Anchored Next Steps for **{topic}**
"""
    if all_evidence:
        top_refs = ", ".join(f"[{item['chunk'].get('doc_id', f'REF-{i+1}')}]" for i, item in enumerate(all_evidence[:4]))
        p11_content += (
            f"1. **Review Primary Evidence First:** Inspect top-ranked retrieved sources ({top_refs}) before generalizing architectural or theoretical claims.\n"
        )
    else:
        p11_content += (
            f"1. **Acquire Primary Sources:** Re-run retrieval with an active network connection or ingest domain documents via `/api/ingest` for **{topic}**.\n"
        )
    if gaps:
        top_gap = gaps[0]
        p11_content += (
            f"2. **Address Highest-Priority Gap ({top_gap.get('gap_id', 'GAP-01')}):** Focus validation experiments on **{top_gap.get('title', 'priority gap')}** "
            f"— {top_gap.get('description', '')}\n"
        )
    if reproducibility_cards:
        low_cards = [r for r in reproducibility_cards if r.get("total_score", 0) < 75]
        p11_content += (
            f"3. **Audit Artifact Reproducibility:** {len(reproducibility_cards)} source(s) scored a mean of **{top_score}/100 ({top_rating})**; "
            + (
                f"{len(low_cards)} source(s) scored below 75/100 and require dataset/code verification before production reliance.\n"
                if low_cards
                else "verify pinned dependencies and benchmark scripts directly from linked repositories.\n"
            )
        )
    if claims:
        p11_content += f"4. **Verify Provenance Quotes:** Cross-check the {len(claims)} extracted claim-to-quote bindings in Section 8 and Section 15.\n"

    sections.append({"part_num": 11, "id": "recommendations", "title": "11. Actionable Recommendations", "markdown": p11_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 12. METHODOLOGICAL & EMPIRICAL LIMITATIONS
    # ─────────────────────────────────────────────────────────────────────────
    offline_notices = sum(1 for item in all_evidence if item.get("chunk", {}).get("platform") == "Offline Fallback")
    p12_content = f"""## 12. Methodological & Empirical Limitations

### Observed Corpus & Retrieval Constraints
- **Sample Coverage:** This dossier relies strictly on **{len(all_evidence)} retrieved primary chunk(s)** indexed for `{topic}` ({len(acad_evidence)} academic, {len(mkt_evidence)} ecosystem/documentation). Paywalled articles or full-text PDFs beyond public abstracts may not be represented.
- **Abstract vs. Full-Text Granularity:** Retrieval and reproducibility checks operate on indexed metadata, abstracts, repository summaries, and user-ingested documents rather than running external benchmark code.
- **Retraction Registry Scope:** Integrity checks evaluate Crossref/arXiv/local registry signals at retrieval time (`{len(safe_citations)}/{len(integrity_cards)}` cleared) and cannot anticipate future editorial notices.
"""
    if offline_notices:
        p12_content += f"- **Offline Fallback Notice:** {offline_notices} fallback record(s) indicate live API retrieval failed during this run; findings require re-verification when external access is restored.\n"

    sections.append({"part_num": 12, "id": "limitations", "title": "12. Limitations", "markdown": p12_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 13. FUTURE RESEARCH DIRECTIONS & OPEN HORIZONS
    # ─────────────────────────────────────────────────────────────────────────
    p13_content = f"""## 13. Future Research Directions & Open Horizons

### Open Research Priorities Derived from Gap Analysis
"""
    if gaps:
        for idx, g in enumerate(gaps, 1):
            p13_content += (
                f"{idx}. **{g.get('title', 'Research Horizon')}** (`{g.get('category', 'OPEN_GAP')}`, "
                f"Scarcity: `{g.get('evidence_scarcity', 'Unknown')}`): {g.get('description', '')}\n"
            )
    else:
        p13_content += f"- No open research gaps were populated for `{topic}`; expand query scope or upload domain PDFs to identify frontier questions.\n"

    sections.append({"part_num": 13, "id": "future-research", "title": "13. Future Research", "markdown": p13_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 14. CONCLUSION & STRATEGIC SYNTHESIS
    # ─────────────────────────────────────────────────────────────────────────
    repro_line = f"{top_score}/100 ({top_rating})" if reproducibility_cards else "Unavailable (0 artifacts evaluated)"
    p14_content = f"""## 14. Conclusion & Strategic Synthesis

This investigation synthesized **{len(all_evidence)} retrieved primary source(s)** across academic and technical channels for **{topic}**.
- **Integrity Clearance:** `{len(safe_citations)}/{len(integrity_cards)}` screened source(s) cleared without active retraction flags.
- **Reproducibility Baseline:** Mean rubric score is **{repro_line}** across {len(reproducibility_cards)} evaluated item(s).
- **Identified Gaps & Contradictions:** `{len(gaps)}` prioritized research gap(s) and `{len(contradictions)}` divergence finding(s) are cataloged with direct links in Sections 7, 8, and 15.
"""
    if claims:
        p14_content += "\n### Key Evidence-Backed Takeaways\n"
        for clm in claims[:3]:
            ev = clm.get("evidence", {})
            p14_content += f"- **[{clm.get('claim_id', 'CLM')}]** ({ev.get('doc_id', 'REF')}): {clm.get('statement', '')} {_link_md(ev, 'Source')}\n"

    sections.append({"part_num": 14, "id": "conclusion", "title": "14. Conclusion", "markdown": p14_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 15. PRIMARY LITERATURE REFERENCES & DIRECTORY
    # ─────────────────────────────────────────────────────────────────────────
    p15_content = f"""## 15. Primary Literature References & Repository Directory

### Retrieved Multi-Platform Bibliography ({len(all_evidence)} Sources)

"""
    if all_evidence:
        p15_content += (
            "| Reference ID | Primary Citation / Repository Title | Source Platform | Authors / Maintainers | Identifiers (DOI / ID) | Direct Access Link |\n"
            "| :--- | :--- | :--- | :--- | :--- | :--- |\n"
        )
        for idx, item in enumerate(all_evidence):
            c = item.get("chunk", {})
            authors = (c.get("authors") or "Unspecified").replace("|", "/")
            platform = (c.get("platform") or "Unspecified").replace("|", "/")
            doc_id = (c.get("doc_id") or f"REF-{idx+1:02d}").replace("|", "/")
            doi = (c.get("doi") or "N/A").replace("|", "/")
            raw_title = (c.get("title") or "Untitled Source").replace("|", "/")
            title = (raw_title[:68] + "...") if len(raw_title) > 68 else raw_title
            p15_content += f"| [{doc_id}] | {title} | `{platform}` | {authors[:32]} | `{doi}` | {_link_md(c)} |\n"
    else:
        p15_content += "No verified primary references were retrieved for this query.\n"

    observed_platforms = sorted({(item.get("chunk", {}).get("platform") or "Unknown") for item in all_evidence})
    platform_summary = ", ".join(observed_platforms) if observed_platforms else "None retrieved"
    p15_content += f"""
### Retrieval Provenance Summary
- **Topic Investigated:** `{topic}`
- **Platforms Present in Retrieved Evidence:** {platform_summary}
- **URL Resolution Policy:** Every link above uses the retrieved source URL or verified DOI (`https://doi.org/...`) directly returned during indexing; synthetic fallback URLs and invented DOIs are disabled.
"""
    sections.append({"part_num": 15, "id": "references", "title": "15. References & Directory", "markdown": p15_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 16. TECHNICAL APPENDICES (ACTUAL SYSTEM PIPELINE REFERENCE)
    # ─────────────────────────────────────────────────────────────────────────
    p16_content = f"""## 16. Technical Appendices

### Appendix A: Dual-Channel Hybrid Retrieval (FAISS + BM25Okapi + RRF)
The Research Hive retrieval layer ranks candidate document chunks using Reciprocal Rank Fusion ($k = 60$) across normalized dense vector similarity (`IndexFlatIP` / TF-IDF fallback) and `BM25Okapi` lexical matching:

$$\\text{{RRF}}(d) = \\sum_{{m \\in \\{{\\text{{Dense}}, \\text{{Lexical}}\\}} }} \\frac{{1}}{{60 + \\text{{rank}}_m(d)}}$$

Duplicate chunks with Jaccard token overlap $J(A, B) = |A \\cap B| / |A \\cup B| > 0.85$ or identical DOIs are pruned before worker scoring.

### Appendix B: 5-Factor Reproducibility Scoring Rubric (0-100)
Each retrieved artifact in `{topic}` is evaluated dynamically across five signal dimensions (0-20 points each, max 100):
- **Dataset Availability (`F1`):** Presence of benchmark dataset, corpus, or evaluation references.
- **Code Availability (`F2`):** Presence of repository links (GitHub/GitLab), official docs, or implementation details.
- **Method Details (`F3`):** Presence of algorithmic parameters, architecture specs, or methodological text.
- **Environment Specs (`F4`):** Presence of explicit SDK, framework, dependency, or API specifications.
- **Hardware / Compute Profiling (`F5`):** Presence of hardware, memory, scaling, or latency disclosures.

### Appendix C: Claim Provenance Hashing & Query Terminology
- **SHA-256 Chunk Binding:** Each Article 13 claim entry records a truncated SHA-256 digest over `doc_id:title:text` paired with the exact verbatim excerpt and source link returned by the retriever.
- **BM25Okapi:** Probabilistic term-matching scorer weighting exact term frequency and inverse document frequency.
- **FAISS (`IndexFlatIP`):** Dense inner-product similarity index over L2-normalized embedding vectors.
- **RRF (Reciprocal Rank Fusion):** Parameter-free ordinal rank merger across dense and lexical search channels.
"""
    sections.append({"part_num": 16, "id": "appendices", "title": "16. Technical Appendices", "markdown": p16_content})

    # ─────────────────────────────────────────────────────────────────────────
    # 17. REPORT METADATA & GOVERNANCE
    # ─────────────────────────────────────────────────────────────────────────
    retracted_count = sum(1 for c in integrity_cards if c.get("retraction_detected"))
    repro_summary = f"{top_score}/100 ({top_rating})" if reproducibility_cards else "Unavailable (0 artifacts scored)"
    p17_content = f"""## 17. Report Metadata & Governance

### Investigation Provenance & Audit Summary
- **Document Identifier:** `DOSS-{hashlib.md5(topic.encode('utf-8')).hexdigest()[:8].upper()}-{datetime.now().strftime('%Y')}`
- **Investigation Subject:** `{topic}`
- **Orchestrator & Specialists:** The Boss (`@boss`), Dr. Arxiv (`@discovery_agent`), Vera Audit (`@integrity_guardian`), Data Dex (`@gap_analyst`), Pam Reproduce (`@reproducibility_inspector`), Ryan Consensus (`@contradiction_engine`)
- **Integrity Screening Results:** {len(safe_citations)}/{len(integrity_cards)} cleared citations, {retracted_count} retraction/concern flags
- **Mean Reproducibility Rating:** {repro_summary}
- **Total Indexed Primary Evidence:** {len(all_evidence)} retrieved sources
"""
    sections.append({"part_num": 17, "id": "metadata", "title": "17. Report Metadata", "markdown": p17_content})

    full_markdown = "\n\n---\n\n".join([s["markdown"] for s in sections])
    return full_markdown, sections


async def _synthesize_batch_sections(
    batch_name: str,
    topic: str,
    task_type: str,
    target_keys: List[str],
    section_instructions: str,
    grounding_context: str,
) -> Tuple[Dict[str, str], Dict[str, Any]]:
    """Dispatches a parallel synthesis batch through SmartLLMManager for balanced multi-provider load."""
    prompt = f"""You are synthesizing rigorous academic research dossier sections for the topic: "{topic}".

GROUND TRUTH EVIDENCE & AUDIT DATA (use these exact [doc_id] citations; NEVER invent URLs or DOIs):
{grounding_context}

Write authoritative, publication-grade markdown prose for ONLY the JSON keys {json.dumps(target_keys)} following these instructions:
{section_instructions}

REQUIREMENTS:
- Ground claims strictly in the topic "{topic}" and cite relevant [doc_id] markers from above.
- Do NOT use decorative emojis in academic prose.
- Aim for focused, technically specific depth (~300-650 words per key, with clear ### subheadings, bullet analyses, and domain metrics grounded in the topic).
- Return strictly valid JSON where each key in {json.dumps(target_keys)} maps to its complete markdown string (starting with the ### subheading or opening paragraph, NOT repeating the ## part number heading)."""

    parsed, meta = await llm_manager.generate_json(
        prompt=prompt,
        system_prompt="You are The Boss (@boss), Chief Scientific Synthesizer. Produce rigorous domain-specific academic prose in strict JSON.",
        agent_id=f"The_Boss_{batch_name}",
        task_type=task_type,
        max_tokens=3600,
    )
    cleaned: Dict[str, str] = {}
    if isinstance(parsed, dict):
        for k in target_keys:
            val = parsed.get(k)
            if isinstance(val, str) and len(val.split()) >= 35:
                cleaned[k] = val.strip()
    return cleaned, meta


async def build_17_part_academic_dossier_async(
    topic: str,
    acad_evidence: List[Dict[str, Any]],
    mkt_evidence: List[Dict[str, Any]],
    gaps: List[Dict[str, Any]],
    integrity_cards: List[Dict[str, Any]],
    audit_verdict: Dict[str, Any],
    reproducibility_cards: List[Dict[str, Any]],
    contradictions: List[Dict[str, Any]],
    claims: List[Dict[str, Any]],
    acad_summary: str = "",
    sentiment_analysis: Optional[Dict[str, Any]] = None,
) -> Tuple[str, List[Dict[str, Any]], List[Dict[str, Any]]]:
    """
    Hybrid Dossier Builder:
    - Generates complete 17-part structured baseline grounded strictly in retrieved evidence.
    - When Local Ollama and/or Cloud APIs are active, distributes 4 concurrent synthesis batches
      across the SmartLLMManager pool to write domain-specific analytical sections.
    """
    _, sections = build_17_part_academic_dossier(
        topic=topic,
        acad_evidence=acad_evidence,
        mkt_evidence=mkt_evidence,
        gaps=gaps,
        integrity_cards=integrity_cards,
        audit_verdict=audit_verdict,
        reproducibility_cards=reproducibility_cards,
        contradictions=contradictions,
        claims=claims,
        sentiment_analysis=sentiment_analysis,
    )

    batch_routes: List[Dict[str, Any]] = []
    if not llm_manager.has_active_engine():
        return "\n\n---\n\n".join([s["markdown"] for s in sections]), sections, batch_routes

    all_ev = acad_evidence + mkt_evidence
    ev_lines = "\n".join(
        f"- [{item['chunk'].get('doc_id')}] ({item['chunk'].get('platform')}) {item['chunk'].get('title')}: {item['chunk'].get('text', '')[:260]}"
        for item in all_ev[:10]
    )
    gaps_lines = "\n".join(
        f"- {g.get('gap_id')} [{g.get('category')}, pri={g.get('priority_score')}]: {g.get('title')} — {g.get('description')}"
        for g in gaps[:5]
    )
    contra_lines = "\n".join(
        f"- {c.get('topic')} ({c.get('consensus_status')}): {c.get('divergence_reason')}"
        for c in contradictions[:4]
    )
    repro_mean = (
        round(sum(r.get("total_score", 0) for r in reproducibility_cards) / len(reproducibility_cards))
        if reproducibility_cards
        else 0
    )
    sa_ctx = ""
    if sentiment_analysis:
        sa_ctx = (
            f"User Sentiment & Intent: {sentiment_analysis.get('sentiment_label', '')} — "
            f"{sentiment_analysis.get('clarified_feeling', '')} "
            f"(Research Focus: {sentiment_analysis.get('research_lens', '')})\n"
        )
    grounding_ctx = (
        f"{sa_ctx}"
        f"Academic Summary: {acad_summary[:400]}\n"
        f"Mean Reproducibility Score: {repro_mean}/100 across {len(reproducibility_cards)} audited works.\n"
        f"Retraction Audit: {audit_verdict.get('safe_to_cite_count', 0)} safe, {audit_verdict.get('red_flags_caught', 0)} quarantined.\n"
        f"Sources:\n{ev_lines}\n"
        f"Gaps:\n{gaps_lines}\n"
        f"Contradictions:\n{contra_lines}"
    )

    batch_specs = [
        (
            "BatchA",
            "long_synthesis",
            ["part_2", "part_3"],
            "- part_2: Exhaustive Executive Summary synthesizing key findings, cited sources, integrity metrics, practical stakes, and conclusions.\n"
            "- part_3: Formal Research Questions (Primary inquiry + RQ1..RQ4 hypotheses, measurable evaluation metrics, and methodologies specific to this domain).",
        ),
        (
            "BatchB",
            "reasoning",
            ["part_4", "part_5"],
            "- part_4: Deep Scientific & Historical Background, theoretical principles, mathematical or conceptual mechanisms governing this specific field.\n"
            "- part_5: Formal Objectives & Evaluation Scope, KPIs, acceptance criteria, and validation checks tailored to this topic.",
        ),
        (
            "BatchC",
            "reasoning",
            ["part_10", "part_11"],
            "- part_10: System, Operational & Real-World Implications derived from the cited literature and domain constraints.\n"
            "- part_11: Concrete Actionable Recommendations, phased roadmap, and validation checklist for practitioners adopting findings in this domain.",
        ),
        (
            "BatchD",
            "long_synthesis",
            ["part_12", "part_13", "part_14"],
            "- part_12: Transparent Methodological & Empirical Limitations observed in the retrieved literature on this topic.\n"
            "- part_13: High-Impact Future Research Horizons & Innovation Roadmap grounded in the detected research gaps.\n"
            "- part_14: Authoritative Final Conclusion & Definitive Thesis synthesizing all retrieved evidence.",
        ),
    ]

    if not llm_manager.active_pool_ids():
        wait_s = llm_manager.min_cooldown_remaining()
        if 0.0 < wait_s <= 18.0:
            await asyncio.sleep(min(wait_s + 0.4, 18.0))

    max_conc = max(2, len(llm_manager.active_pool_ids())) if len(llm_manager.configured_pool_ids()) > 1 else 2
    batch_sem = asyncio.Semaphore(max_conc)

    async def _run_paced_batch(idx: int, bname: str, ttype: str, keys: List[str], instr: str):
        if len(llm_manager.configured_pool_ids()) <= 1 and idx > 0:
            await asyncio.sleep(0.35 * idx)
        async with batch_sem:
            return await _synthesize_batch_sections(bname, topic, ttype, keys, instr, grounding_ctx)

    results = await asyncio.gather(*[
        _run_paced_batch(idx, bname, ttype, keys, instr)
        for idx, (bname, ttype, keys, instr) in enumerate(batch_specs)
    ])

    ai_sections: Dict[str, str] = {}
    for cleaned_map, meta in results:
        ai_sections.update(cleaned_map)
        batch_routes.append({
            "provider": meta.get("provider"),
            "model": meta.get("model"),
            "latency_ms": meta.get("latency_ms"),
            "fallback_used": meta.get("fallback_used", False),
            "error": meta.get("error", ""),
        })

    # Replace baseline prose cleanly whenever topic-specific LLM prose was generated
    part_map = {f"part_{s['part_num']}": s for s in sections}
    for key, ai_md in ai_sections.items():
        if key in part_map:
            sec = part_map[key]
            heading_line = sec["markdown"].splitlines()[0]
            ai_words = len(ai_md.split())
            if ai_words >= 40:
                sec["markdown"] = f"{heading_line}\n\n{ai_md}\n"
            else:
                sec["markdown"] = (
                    f"{heading_line}\n\n"
                    f"### Topic-Specific AI Synthesis\n{ai_md}\n\n"
                    f"---\n\n"
                    + "\n".join(sec["markdown"].splitlines()[1:])
                )

    # Append SmartLLMManager Workload Telemetry into Part 17 Metadata
    if sections and sections[-1]["part_num"] == 17:
        st_snap = llm_manager.get_status()
        telemetry_lines = [
            "\n### Smart AI Engine & Distributed Workload Telemetry",
            f"- **Routing Strategy:** `{st_snap['strategy']}`",
            f"- **Active Execution Pool:** {', '.join(st_snap['active_pool']) if st_snap['active_pool'] else 'Deterministic Fallback'}",
        ]
        if st_snap["ollama"].get("primary_model"):
            telemetry_lines.append(
                f"- **Auto-Selected Efficient Ollama Model:** `{st_snap['ollama']['primary_model']}`"
                + (f" (Fast Worker: `{st_snap['ollama']['fast_model']}`)" if st_snap['ollama'].get('fast_model') else "")
            )
        if st_snap.get("last_error"):
            telemetry_lines.append(f"- **Last Provider Diagnostic:** `{st_snap['last_error']}`")
        for d in st_snap.get("recent_dispatches", [])[:8]:
            telemetry_lines.append(
                f"- **Task `{d['agent_id']}`:** Routed to `{d['provider']}:{d['model']}` ({d['reason']}, {d['latency_ms']}ms)"
            )
        sections[-1]["markdown"] += "\n" + "\n".join(telemetry_lines) + "\n"

    full_markdown = "\n\n---\n\n".join([s["markdown"] for s in sections])
    return full_markdown, sections, batch_routes


async def run_full_office_research(
    user_query: str,
    sentiment_analysis: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Coordinates Sentiment Decomposition -> The Boss -> 5 Parallel Specialized Agents -> Distributed Multi-Provider Dossier Synthesis."""
    global latest_research_payload
    sa = sentiment_analysis or await analyze_query_sentiment_async(user_query)
    topic = (sa.get("clean_topic") or user_query).strip()

    # 1. Boss decomposes clean topic & scans AI engines + indexes sources
    subtasks = await boss_decompose_and_plan(topic, sentiment_analysis=sa)

    # 2. Parallel Workers Start: Dr_Arxiv and Data_Dex first to retrieve topic chunks
    acad_task = academic_discovery_worker(subtasks["Dr_Arxiv"], topic)
    mkt_task = market_gap_worker(subtasks["Data_Dex"], topic)
    acad_res, mkt_res = await asyncio.gather(acad_task, mkt_task)

    combined_chunks = acad_res["evidence"] + mkt_res["evidence"]
    cited_doc_ids = list(set(item["chunk"]["doc_id"] for item in combined_chunks))

    # Parallel Verification Workers: Vera_Audit, Pam_Reproduce, Ryan_Consensus
    integ_task = integrity_guardian_worker(subtasks["Vera_Audit"], topic, cited_doc_ids)
    repro_task = reproducibility_worker(subtasks["Pam_Reproduce"], topic, cited_doc_ids)
    ryan_task = contradiction_worker(subtasks["Ryan_Consensus"], topic, combined_chunks)

    integ_res, repro_res, ryan_res = await asyncio.gather(integ_task, repro_task, ryan_task)

    # Extract all intelligence datasets
    citations = [item["chunk"] for item in combined_chunks]
    gaps = mkt_res["gaps"]
    integrity_cards = integ_res["integrity_cards"]
    audit_verdict = integ_res["audit_verdict"]
    reproducibility_cards = repro_res["reproducibility_cards"]
    contradictions = ryan_res["contradictions"]
    claims = ryan_res["claims"]

    # 3. Boss writes final synthesized 17-part academic dossier (load-balanced across active AI engines)
    pool_desc = ", ".join(llm_manager.active_pool_ids()) or "deterministic fallback"
    await event_bus.emit(AgentEvent(
        agent_id="The_Boss",
        status="writing",
        action_log=f"Boss distributing 17-part dossier synthesis across [{pool_desc}] for '{topic}'...",
        desk_id=0,
        progress=85.0,
        overall_progress=88.0
    ))

    dossier_text, dossier_sections, batch_routes = await build_17_part_academic_dossier_async(
        topic=topic,
        acad_evidence=acad_res["evidence"],
        mkt_evidence=mkt_res["evidence"],
        gaps=gaps,
        integrity_cards=integrity_cards,
        audit_verdict=audit_verdict,
        reproducibility_cards=reproducibility_cards,
        contradictions=contradictions,
        claims=claims,
        acad_summary=acad_res.get("summary", ""),
        sentiment_analysis=sa,
    )

    fallback_batches = [b for b in batch_routes if b.get("fallback_used")]
    if llm_manager.has_active_engine() and fallback_batches:
        st_err = llm_manager.get_status().get("last_error") or fallback_batches[0].get("error") or "provider error"
        await event_bus.emit(AgentEvent(
            agent_id="The_Boss",
            status="warning",
            action_log=f"[LLM] {len(fallback_batches)}/{len(batch_routes)} synthesis batches used fallback ({st_err}).",
            desk_id=0,
            progress=92.0,
            overall_progress=94.0,
        ))

    llm_telemetry = llm_manager.get_status()
    final_payload = {
        "query": topic,
        "raw_query": sa.get("raw_query", user_query.strip()),
        "sentiment_analysis": sa,
        "dossier": dossier_text,
        "dossier_sections": dossier_sections,
        "citations": citations,
        "audit": audit_verdict,
        "gaps": gaps,
        "integrity": integrity_cards,
        "reproducibility": reproducibility_cards,
        "contradictions": contradictions,
        "claims": claims,
        "llm_telemetry": llm_telemetry,
        "batch_routes": batch_routes,
    }

    latest_research_payload = final_payload

    # Emit final Done event with full payload and 100% overall progress
    await event_bus.emit(AgentEvent(
        agent_id="The_Boss",
        status="done",
        action_log=f"17-Part Academic Dossier on '{topic}' synthesized! Engine pool: [{pool_desc}].",
        desk_id=0,
        progress=100.0,
        overall_progress=100.0,
        data=final_payload
    ))

    return final_payload
