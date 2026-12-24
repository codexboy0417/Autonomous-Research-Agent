"""
Research Vault Exporters: BibTeX (.bib), RIS (.ris), Markdown Bundle, and Structured JSON
Generates citation-manager-ready exports directly from included sources stored in ResearchVault.
"""
import json
import re
from typing import Any, Dict, List

try:
    from backend.vault import ResearchVault
except ImportError:
    from vault import ResearchVault


def _bib_key(src: Dict[str, Any], idx: int) -> str:
    authors = src.get("authors") or []
    first = re.sub(r"[^a-zA-Z0-9]", "", (authors[0].split()[-1] if authors else "anon")).lower() or "anon"
    year = src.get("year") or "nd"
    word = ""
    for w in re.findall(r"[a-zA-Z0-9]+", src.get("title") or ""):
        if len(w) >= 4:
            word = w.lower()
            break
    return f"{first}{year}{word or idx}"


def _escape_bib(val: str) -> str:
    return (val or "").replace("{", "\\{").replace("}", "\\}").replace("\n", " ").strip()


def export_bibtex(vault: ResearchVault, run_id: str) -> str:
    """Export all INCLUDED sources in a run to standard BibTeX entries."""
    sources = vault.get_all_included_sources(run_id)
    entries: List[str] = []
    used_keys = set()

    for idx, src in enumerate(sources, 1):
        base_k = _bib_key(src, idx)
        key = base_k
        suffix = 97
        while key in used_keys:
            key = f"{base_k}{chr(suffix)}"
            suffix += 1
        used_keys.add(key)

        stype = src.get("source_type") or "article"
        bib_type = "article" if stype in ("journal", "paper") else ("misc" if stype in ("preprint", "code_repo", "dataset", "web_article") else "misc")
        authors = " and ".join(src.get("authors") or ["Unknown"])
        lines = [
            f"@{bib_type}{{{key},",
            f"  title = {{{_escape_bib(src.get('title', 'Untitled'))}}},",
            f"  author = {{{_escape_bib(authors)}}},",
        ]
        if src.get("year"):
            lines.append(f"  year = {{{src['year']}}},")
        if src.get("venue"):
            field = "journal" if bib_type == "article" else "howpublished"
            lines.append(f"  {field} = {{{_escape_bib(src['venue'])}}},")
        if src.get("doi"):
            lines.append(f"  doi = {{{_escape_bib(src['doi'])}}},")
        if src.get("arxiv_id"):
            lines.append(f"  eprint = {{{_escape_bib(src['arxiv_id'])}}},")
            lines.append("  archivePrefix = {arXiv},")
        if src.get("url"):
            lines.append(f"  url = {{{_escape_bib(src['url'])}}},")
        lines.append("}")
        entries.append("\n".join(lines))

    return "\n\n".join(entries)


def export_ris(vault: ResearchVault, run_id: str) -> str:
    """Export all INCLUDED sources in a run to standard RIS format (Zotero / Mendeley)."""
    sources = vault.get_all_included_sources(run_id)
    blocks: List[str] = []
    for src in sources:
        stype = src.get("source_type") or "paper"
        ty = "JOUR" if stype in ("journal", "paper") else ("COMP" if stype == "code_repo" else ("DATA" if stype == "dataset" else "ELEC"))
        lines = [f"TY  - {ty}", f"TI  - {(src.get('title') or 'Untitled').strip()}"]
        for a in src.get("authors") or []:
            lines.append(f"AU  - {a}")
        if src.get("year"):
            lines.append(f"PY  - {src['year']}")
        if src.get("venue"):
            lines.append(f"JO  - {src['venue']}")
        if src.get("doi"):
            lines.append(f"DO  - {src['doi']}")
        if src.get("url"):
            lines.append(f"UR  - {src['url']}")
        if src.get("abstract"):
            lines.append(f"AB  - {' '.join(src['abstract'].split())[:1200]}")
        lines.append("ER  - ")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def export_markdown_bundle(vault: ResearchVault, run_id: str) -> str:
    """Export complete synthesized report + structured tables in clean Markdown."""
    sections = vault.get_synthesis(run_id)
    if sections:
        return "\n\n---\n\n".join(s["markdown"] for s in sections)
    overview = vault.get_run_overview(run_id) or {}
    return f"# Research Run {run_id}\n\nTopic: {overview.get('clean_topic', '')}\nNo synthesis sections saved yet."


def export_json_bundle(vault: ResearchVault, run_id: str) -> str:
    """Export complete structured Research Vault JSON for downstream programmatic use."""
    overview = vault.get_run_overview(run_id)
    bundle = {
        "overview": overview,
        "sources_included": vault.get_all_included_sources(run_id),
        "lineage": vault.get_lineage(run_id),
        "dead_ends": vault.get_dead_ends(run_id),
        "claims": vault.query_claims(run_id, limit=500).get("claims", []),
        "methods_benchmarks": vault.get_methods_benchmarks(run_id),
        "contradictions": vault.get_contradictions(run_id),
        "gaps_novelty": vault.get_gaps_novelty(run_id),
        "synthesis_sections": vault.get_synthesis(run_id),
    }
    return json.dumps(bundle, indent=2, ensure_ascii=False)
