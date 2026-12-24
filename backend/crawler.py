"""
Deep Multi-Source Crawler, Citation Snowballer & Full-Text Harvester
Pulls candidates from OpenAlex, Semantic Scholar, arXiv, Crossref, EuropePMC,
ClinicalTrials.gov, GitHub (+ READMEs), HuggingFace Datasets, Wikipedia, and Open Web,
runs PRISMA deduplication/screening, performs backward/forward citation snowballing,
and downloads & parses full-text PDFs/XML/HTML up to configurable page budgets (50..1,100+ pages).
"""
import asyncio
import hashlib
import re
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

import httpx

try:
    from backend.parser import (
        parse_html_document,
        parse_jats_xml,
        parse_markdown_or_text,
        parse_pdf_bytes,
    )
    from backend.vault import DEPTH_PRESETS, ResearchVault
except ImportError:
    from parser import (
        parse_html_document,
        parse_jats_xml,
        parse_markdown_or_text,
        parse_pdf_bytes,
    )
    from vault import DEPTH_PRESETS, ResearchVault


USER_AGENT = "AutonomousResearchHive/2.0 (mailto:research-hive@local.invalid)"

_STOPWORDS = {
    "with", "from", "into", "under", "over", "using", "based", "study",
    "analysis", "evaluation", "comprehensive", "advanced", "the", "and", "for",
    "between", "through", "across", "about", "towards", "via", "research",
    "paper", "papers", "overview", "review",
}

_BIO_MED_HINTS = (
    "cancer", "tumor", "clinical", "patient", "drug", "therapy", "vaccine",
    "protein", "gene", "genomic", "disease", "medical", "biology", "mrna",
    "diabetes", "alzheimer", "cardiac", "virus", "antibiotic", "trial",
    "oncology", "neuro", "pharmac", "biomarker", "crispr", "diagnosis",
)


def _topic_keywords(topic: str) -> List[str]:
    words = [w.lower() for w in re.findall(r"[a-zA-Z0-9]+", topic) if len(w) > 2]
    kept = [w for w in words if w not in _STOPWORDS]
    return kept or words[:4]


def _normalize_title_tokens(title: str) -> Set[str]:
    return set(re.findall(r"\b[a-zA-Z0-9]{3,}\b", (title or "").lower()))


def _jaccard(a: Set[str], b: Set[str]) -> float:
    if not a or not b:
        return 0.0
    inter = len(a.intersection(b))
    union = len(a.union(b))
    return inter / union if union else 0.0


def _score_relevance(candidate: Dict[str, Any], topic_kws: List[str]) -> float:
    if not topic_kws:
        return 0.6
    title = (candidate.get("title") or "").lower()
    abstract = (candidate.get("abstract") or "").lower()
    title_hits = sum(1 for k in topic_kws if k in title)
    abs_hits = sum(1 for k in topic_kws if k in abstract)
    # Weight exact title coverage strongly while rewarding abstract depth and citations
    score = (0.65 * (title_hits / len(topic_kws))) + (0.35 * (abs_hits / len(topic_kws)))
    if len(topic_kws) >= 2 and title_hits == 0 and abs_hits <= 1:
        score *= 0.45
    cit = int(candidate.get("citation_count") or 0)
    if cit >= 50:
        score = min(1.0, score + 0.08)
    return round(min(1.0, score), 3)


def _reconstruct_openalex_abstract(inv_idx: Optional[Dict[str, List[int]]]) -> str:
    if not isinstance(inv_idx, dict) or not inv_idx:
        return ""
    pos_words: List[Tuple[int, str]] = []
    for tok, positions in inv_idx.items():
        for pos in (positions or []):
            pos_words.append((pos, tok))
    if not pos_words:
        return ""
    pos_words.sort(key=lambda pair: pair[0])
    return " ".join(w for _, w in pos_words[:420])


def _stable_doc_id(prefix: str, key: str) -> str:
    return f"{prefix}-{hashlib.md5(key.encode('utf-8')).hexdigest()[:8].upper()}"


async def _get_json(client: httpx.AsyncClient, url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 12.0) -> Optional[Any]:
    try:
        r = await client.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        if r.status_code == 200:
            return r.json()
    except Exception:
        pass
    return None


async def _get_text(client: httpx.AsyncClient, url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 12.0) -> str:
    try:
        r = await client.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        if r.status_code == 200:
            return r.text
    except Exception:
        pass
    return ""


async def _fetch_openalex(client: httpx.AsyncClient, query: str, per_page: int = 20, sort_by_cit: bool = False) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    sort_param = "&sort=cited_by_count:desc" if sort_by_cit else ""
    url = (
        f"https://api.openalex.org/works?search={q}&per-page={per_page}{sort_param}"
        "&select=id,doi,title,publication_year,cited_by_count,authorships,primary_location,"
        "best_oa_location,open_access,referenced_works,cited_by_api_url,is_retracted,abstract_inverted_index"
    )
    data = await _get_json(client, url)
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []
    for work in data.get("results") or []:
        title = " ".join(str(work.get("title") or "").split())
        if not title:
            continue
        doi = str(work.get("doi") or "").replace("https://doi.org/", "").strip()
        oa_loc = work.get("best_oa_location") or {}
        prim_loc = work.get("primary_location") or {}
        source_url = (f"https://doi.org/{doi}" if doi else "") or (prim_loc.get("landing_page_url") or "") or str(work.get("id") or "")
        if not source_url:
            continue
        pdf_url = (oa_loc.get("pdf_url") or (work.get("open_access") or {}).get("oa_url") or "").strip()
        if pdf_url and "arxiv.org/abs/" in pdf_url:
            pdf_url = pdf_url.replace("/abs/", "/pdf/") + ".pdf"
        venue = ((prim_loc.get("source") or {}).get("display_name") or "").strip()
        authors = [
            ((a.get("author") or {}).get("display_name") or "").strip()
            for a in (work.get("authorships") or [])[:8]
        ]
        authors = [a for a in authors if a]
        abstract = _reconstruct_openalex_abstract(work.get("abstract_inverted_index"))
        oa_id = str(work.get("id") or "")
        arxiv_id = ""
        if "arxiv.org" in source_url or doi.startswith("10.48550/arXiv."):
            arxiv_id = doi.replace("10.48550/arXiv.", "") or source_url.split("/")[-1]
            if not pdf_url:
                pdf_url = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
        is_ret = bool(work.get("is_retracted"))
        out.append({
            "doc_id": _stable_doc_id("OAX", doi or oa_id or title),
            "title": title,
            "authors": authors,
            "year": work.get("publication_year"),
            "venue": venue or "OpenAlex",
            "source_provider": "OpenAlex",
            "source_type": "paper",
            "url": source_url,
            "pdf_url": pdf_url,
            "doi": doi,
            "arxiv_id": arxiv_id,
            "citation_count": int(work.get("cited_by_count") or 0),
            "abstract": abstract,
            "integrity_status": "RETRACTED" if is_ret else "ACTIVE",
            "retraction_notes": "Flagged is_retracted=true in OpenAlex." if is_ret else "",
            "raw_metadata": {
                "openalex_id": oa_id,
                "referenced_works": (work.get("referenced_works") or [])[:25],
                "cited_by_api_url": work.get("cited_by_api_url") or "",
            },
        })
    return out


async def _fetch_semantic_scholar(client: httpx.AsyncClient, query: str, limit: int = 15) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = (
        f"https://api.semanticscholar.org/graph/v1/paper/search?query={q}&limit={limit}"
        "&fields=paperId,title,year,authors,venue,citationCount,influentialCitationCount,openAccessPdf,abstract,externalIds,tldr,url"
    )
    data = await _get_json(client, url)
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []
    for p in data.get("data") or []:
        title = " ".join(str(p.get("title") or "").split())
        if not title:
            continue
        ext = p.get("externalIds") or {}
        doi = str(ext.get("DOI") or "").strip()
        arxiv_id = str(ext.get("ArXiv") or "").strip()
        oa_pdf = ((p.get("openAccessPdf") or {}).get("url") or "").strip()
        if arxiv_id and not oa_pdf:
            oa_pdf = f"https://arxiv.org/pdf/{arxiv_id}.pdf"
        source_url = (
            (f"https://doi.org/{doi}" if doi else "")
            or (f"https://arxiv.org/abs/{arxiv_id}" if arxiv_id else "")
            or str(p.get("url") or "")
        )
        if not source_url:
            continue
        authors = [(a.get("name") or "").strip() for a in (p.get("authors") or [])[:8] if a.get("name")]
        abstract = (p.get("abstract") or "").strip()
        if not abstract and isinstance(p.get("tldr"), dict):
            abstract = (p["tldr"].get("text") or "").strip()
        s2_id = str(p.get("paperId") or "")
        out.append({
            "doc_id": f"ARX-{arxiv_id}" if arxiv_id else _stable_doc_id("S2", doi or s2_id or title),
            "title": title,
            "authors": authors,
            "year": p.get("year"),
            "venue": (p.get("venue") or "Semantic Scholar").strip(),
            "source_provider": "Semantic Scholar",
            "source_type": "paper",
            "url": source_url,
            "pdf_url": oa_pdf,
            "doi": doi,
            "arxiv_id": arxiv_id,
            "citation_count": int(p.get("citationCount") or 0),
            "influential_citation_count": int(p.get("influentialCitationCount") or 0),
            "abstract": abstract,
            "integrity_status": "ACTIVE",
            "raw_metadata": {"s2_id": s2_id},
        })
    return out


async def _fetch_arxiv(client: httpx.AsyncClient, query: str, max_results: int = 16) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = f"https://export.arxiv.org/api/query?search_query=all:{q}&start=0&max_results={max_results}"
    xml_txt = await _get_text(client, url, timeout=14.0)
    if not xml_txt:
        return []
    out: List[Dict[str, Any]] = []
    try:
        root = ET.fromstring(xml_txt)
        ns = {"atom": "http://www.w3.org/2005/Atom"}
        for entry in root.findall("atom:entry", ns):
            title_el = entry.find("atom:title", ns)
            sum_el = entry.find("atom:summary", ns)
            id_el = entry.find("atom:id", ns)
            pub_el = entry.find("atom:published", ns)
            if title_el is None or sum_el is None or id_el is None:
                continue
            paper_url = (id_el.text or "").strip()
            if "/abs/" not in paper_url:
                continue
            arxiv_id = paper_url.split("/abs/")[-1].strip()
            title = " ".join((title_el.text or "").split())
            abstract = " ".join((sum_el.text or "").split())
            if not title or not abstract:
                continue
            year = int(pub_el.text[:4]) if (pub_el is not None and pub_el.text and pub_el.text[:4].isdigit()) else None
            authors = [
                (a.find("atom:name", ns).text or "").strip()
                for a in entry.findall("atom:author", ns)
                if a.find("atom:name", ns) is not None
            ]
            out.append({
                "doc_id": f"ARX-{arxiv_id}",
                "title": title,
                "authors": [a for a in authors if a][:8],
                "year": year,
                "venue": "arXiv Preprint",
                "source_provider": "arXiv",
                "source_type": "preprint",
                "url": f"https://arxiv.org/abs/{arxiv_id}",
                "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}.pdf",
                "doi": f"10.48550/arXiv.{arxiv_id}",
                "arxiv_id": arxiv_id,
                "citation_count": 0,
                "abstract": abstract,
                "integrity_status": "ACTIVE",
                "raw_metadata": {},
            })
    except Exception:
        pass
    return out


async def _fetch_crossref(client: httpx.AsyncClient, query: str, rows: int = 12) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = f"https://api.crossref.org/works?query={q}&rows={rows}&sort=relevance"
    data = await _get_json(client, url)
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []
    for it in (data.get("message") or {}).get("items") or []:
        tlist = it.get("title") or []
        doi = (it.get("DOI") or "").strip()
        if not tlist or not doi:
            continue
        title = " ".join(str(tlist[0]).split())
        venue = (it.get("container-title") or ["Peer-Reviewed Journal"])[0]
        raw_abs = re.sub(r"<[^>]+>", " ", str(it.get("abstract") or "")).strip()
        abstract = " ".join(raw_abs.split())
        updates = it.get("update-to") or []
        is_ret = any("retract" in str(u.get("type", "")).lower() for u in updates) or ("retracted" in title.lower())
        is_corr = any(k in str(u.get("type", "")).lower() for u in updates for k in ("corrigend", "errat", "correct"))
        issued = ((it.get("issued") or {}).get("date-parts") or [[None]])[0]
        year = issued[0] if issued and isinstance(issued[0], int) else None
        authors = []
        for a in (it.get("author") or [])[:8]:
            full = f"{a.get('given', '')} {a.get('family', '')}".strip()
            if full:
                authors.append(full)
        pdf_url = ""
        for lnk in it.get("link") or []:
            if "pdf" in str(lnk.get("content-type", "")).lower() and lnk.get("URL"):
                pdf_url = str(lnk["URL"]).strip()
                break
        out.append({
            "doc_id": _stable_doc_id("CR", doi),
            "title": title,
            "authors": authors,
            "year": year,
            "venue": venue,
            "source_provider": "Crossref",
            "source_type": "journal",
            "url": f"https://doi.org/{doi}",
            "pdf_url": pdf_url,
            "doi": doi,
            "arxiv_id": "",
            "citation_count": int(it.get("is-referenced-by-count") or 0),
            "abstract": abstract,
            "integrity_status": "RETRACTED" if is_ret else ("CORRECTED" if is_corr else "ACTIVE"),
            "retraction_notes": (
                f"Retraction notice detected in Crossref update-to metadata for DOI {doi}." if is_ret else ""
            ),
            "raw_metadata": {"publisher": it.get("publisher", "")},
        })
    return out


async def _fetch_europepmc(client: httpx.AsyncClient, query: str, page_size: int = 10) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = f"https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={q}&format=json&resultType=core&pageSize={page_size}"
    data = await _get_json(client, url)
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []
    for res in (data.get("resultList") or {}).get("result") or []:
        title = " ".join(str(res.get("title") or "").split())
        if not title:
            continue
        pmcid = str(res.get("pmcid") or "").strip()
        pmid = str(res.get("pmid") or "").strip()
        doi = str(res.get("doi") or "").strip()
        source_url = (
            (f"https://europepmc.org/article/MED/{pmid}" if pmid else "")
            or (f"https://europepmc.org/article/PMC/{pmcid}" if pmcid else "")
            or (f"https://doi.org/{doi}" if doi else "")
        )
        if not source_url:
            continue
        year = int(res["pubYear"]) if str(res.get("pubYear") or "").isdigit() else None
        raw_abs = re.sub(r"<[^>]+>", " ", str(res.get("abstractText") or "")).strip()
        authors = [s.strip() for s in str(res.get("authorString") or "").split(",") if s.strip()][:8]
        out.append({
            "doc_id": f"PMC-{pmcid}" if pmcid else _stable_doc_id("EPMC", pmid or doi or title),
            "title": title,
            "authors": authors,
            "year": year,
            "venue": (res.get("journalTitle") or "EuropePMC").strip(),
            "source_provider": "EuropePMC",
            "source_type": "journal",
            "url": source_url,
            "pdf_url": f"https://www.ebi.ac.uk/europepmc/webservices/rest/{pmcid}/fullTextXML" if (pmcid and res.get("isOpenAccess") == "Y") else "",
            "doi": doi,
            "arxiv_id": "",
            "citation_count": int(res.get("citedByCount") or 0),
            "abstract": raw_abs,
            "integrity_status": "ACTIVE",
            "raw_metadata": {"pmcid": pmcid, "is_oa": res.get("isOpenAccess") == "Y"},
        })
    return out


async def _fetch_clinical_trials(client: httpx.AsyncClient, query: str, page_size: int = 8) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = f"https://clinicaltrials.gov/api/v2/studies?query.term={q}&pageSize={page_size}"
    data = await _get_json(client, url)
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []
    for st in data.get("studies") or []:
        ps = st.get("protocolSection") or {}
        id_mod = ps.get("identificationModule") or {}
        st_mod = ps.get("statusModule") or {}
        desc_mod = ps.get("descriptionModule") or {}
        nct = (id_mod.get("nctId") or "").strip()
        title = (id_mod.get("briefTitle") or "").strip()
        if not nct or not title:
            continue
        overall = (st_mod.get("overallStatus") or "").strip()
        why_stopped = (st_mod.get("whyStopped") or "").strip()
        summary = (desc_mod.get("briefSummary") or "").strip()
        if why_stopped:
            summary = f"[Status: {overall} — Why Stopped: {why_stopped}] {summary}"
        start_date = ((st_mod.get("startDateStruct") or {}).get("date") or "")[:4]
        year = int(start_date) if start_date.isdigit() else None
        out.append({
            "doc_id": f"TRIAL-{nct}",
            "title": f"{title} ({nct}, {overall})",
            "authors": [((ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name", "Trial Sponsor")],
            "year": year,
            "venue": "ClinicalTrials.gov",
            "source_provider": "ClinicalTrials.gov",
            "source_type": "clinical_trial",
            "url": f"https://clinicaltrials.gov/study/{nct}",
            "pdf_url": "",
            "doi": "",
            "arxiv_id": "",
            "citation_count": 0,
            "abstract": summary,
            "integrity_status": "TERMINATED_STUDY" if overall in ("TERMINATED", "WITHDRAWN", "SUSPENDED") else "ACTIVE",
            "retraction_notes": why_stopped,
            "raw_metadata": {"status": overall, "why_stopped": why_stopped},
        })
    return out


async def _fetch_github(client: httpx.AsyncClient, query: str, per_page: int = 8) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = f"https://api.github.com/search/repositories?q={q}&sort=stars&order=desc&per_page={per_page}"
    data = await _get_json(client, url)
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []
    for repo in data.get("items") or []:
        full_name = (repo.get("full_name") or "").strip()
        html_url = (repo.get("html_url") or "").strip()
        if not full_name or not html_url:
            continue
        stars = int(repo.get("stargazers_count") or 0)
        lang = repo.get("language") or "Multi-language"
        desc = (repo.get("description") or "").strip()
        branch = repo.get("default_branch") or "main"
        archived = bool(repo.get("archived"))
        updated = str(repo.get("updated_at") or "")[:4]
        year = int(updated) if updated.isdigit() else None
        out.append({
            "doc_id": _stable_doc_id("GH", full_name),
            "title": f"{full_name} ({stars:,} stars, {lang})" + (" [ARCHIVED]" if archived else ""),
            "authors": [(repo.get("owner") or {}).get("login", "Maintainers")],
            "year": year,
            "venue": f"GitHub ({lang})",
            "source_provider": "GitHub",
            "source_type": "code_repo",
            "url": html_url,
            "pdf_url": f"https://raw.githubusercontent.com/{full_name}/{branch}/README.md",
            "doi": "",
            "arxiv_id": "",
            "citation_count": stars,
            "abstract": f"{desc} [Open issues: {repo.get('open_issues_count', 0)}, Archived: {archived}]",
            "integrity_status": "ARCHIVED_REPO" if archived else "ACTIVE",
            "raw_metadata": {"full_name": full_name, "stars": stars, "archived": archived, "license": (repo.get("license") or {}).get("spdx_id", "")},
        })
    return out


async def _fetch_huggingface_datasets(client: httpx.AsyncClient, query: str, limit: int = 6) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = f"https://huggingface.co/api/datasets?search={q}&sort=downloads&direction=-1&limit={limit}"
    data = await _get_json(client, url)
    if not isinstance(data, list):
        return []
    out: List[Dict[str, Any]] = []
    for ds in data:
        ds_id = (ds.get("id") or "").strip()
        if not ds_id:
            continue
        downloads = int(ds.get("downloads") or 0)
        desc = (ds.get("description") or "").strip() or f"Public dataset {ds_id} on Hugging Face ({downloads:,} downloads)."
        tags = ", ".join(str(t) for t in (ds.get("tags") or [])[:6])
        out.append({
            "doc_id": _stable_doc_id("HFDS", ds_id),
            "title": f"Dataset: {ds_id} ({downloads:,} downloads)",
            "authors": [ds.get("author") or ds_id.split("/")[0]],
            "year": None,
            "venue": "HuggingFace Datasets",
            "source_provider": "HuggingFace",
            "source_type": "dataset",
            "url": f"https://huggingface.co/datasets/{ds_id}",
            "pdf_url": f"https://huggingface.co/datasets/{ds_id}/raw/main/README.md",
            "doi": "",
            "arxiv_id": "",
            "citation_count": downloads,
            "abstract": f"{desc[:600]} Tags: {tags}",
            "integrity_status": "ACTIVE",
            "raw_metadata": {"downloads": downloads},
        })
    return out


async def _fetch_wikipedia_full(client: httpx.AsyncClient, query: str, limit: int = 3) -> List[Dict[str, Any]]:
    q = urllib.parse.quote_plus(query)
    url = (
        f"https://en.wikipedia.org/w/api.php?action=query&generator=search&gsrsearch={q}"
        f"&gsrlimit={limit}&prop=extracts|info&explaintext=1&inprop=url&format=json"
    )
    data = await _get_json(client, url)
    pages = (data.get("query") or {}).get("pages") if isinstance(data, dict) else None
    if not isinstance(pages, dict):
        return []
    out: List[Dict[str, Any]] = []
    for pid, p in pages.items():
        title = (p.get("title") or "").strip()
        extract = (p.get("extract") or "").strip()
        fullurl = (p.get("fullurl") or "").strip()
        if not title or len(extract) < 120 or not fullurl:
            continue
        out.append({
            "doc_id": _stable_doc_id("WIKI", title),
            "title": f"{title} (Wikipedia Reference)",
            "authors": ["Wikipedia Contributors"],
            "year": None,
            "venue": "Wikipedia",
            "source_provider": "Wikipedia",
            "source_type": "encyclopedia",
            "url": fullurl,
            "pdf_url": "",
            "doi": "",
            "arxiv_id": "",
            "citation_count": 0,
            "abstract": extract[:900],
            "integrity_status": "ACTIVE",
            "raw_metadata": {"full_extract": extract[:32000]},
        })
    return out


async def _fetch_duckduckgo_web(client: httpx.AsyncClient, query: str, limit: int = 8) -> List[Dict[str, Any]]:
    """Lightweight web search across technical blogs, docs, postmortems, and university pages."""
    q = urllib.parse.quote_plus(query)
    url = f"https://html.duckduckgo.com/html/?q={q}"
    html = await _get_text(
        client,
        url,
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36"},
        timeout=10.0,
    )
    if not html:
        return []
    out: List[Dict[str, Any]] = []
    try:
        from bs4 import BeautifulSoup

        soup = BeautifulSoup(html, "html.parser")
        for res in soup.select("div.result")[:limit * 2]:
            a = res.select_one("a.result__a")
            snip = res.select_one("a.result__snippet")
            if not a:
                continue
            href = (a.get("href") or "").strip()
            if "uddg=" in href:
                parsed = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                href = (parsed.get("uddg") or [href])[0]
            if not href.startswith(("http://", "https://")) or "duckduckgo.com" in href:
                continue
            title = a.get_text(" ", strip=True)
            snippet = snip.get_text(" ", strip=True) if snip else ""
            if not title:
                continue
            domain = urllib.parse.urlparse(href).netloc
            out.append({
                "doc_id": _stable_doc_id("WEB", href),
                "title": title,
                "authors": [domain],
                "year": None,
                "venue": domain,
                "source_provider": "OpenWeb",
                "source_type": "web_article",
                "url": href,
                "pdf_url": href if href.lower().endswith(".pdf") else "",
                "doi": "",
                "arxiv_id": "",
                "citation_count": 0,
                "abstract": snippet,
                "integrity_status": "ACTIVE",
                "raw_metadata": {"fetch_html": not href.lower().endswith(".pdf")},
            })
            if len(out) >= limit:
                break
    except Exception:
        pass
    return out


async def _snowball_openalex_citations(
    client: httpx.AsyncClient,
    seed_sources: List[Dict[str, Any]],
    max_per_seed: int = 4,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Traverse backward references and forward citations on highest-impact OpenAlex seeds."""
    discovered: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []

    for seed in seed_sources:
        meta = seed.get("raw_metadata") or {}
        src_doc_id = seed["doc_id"]

        # 1. Backward references (roots / foundations)
        ref_ids = [r.split("/")[-1] for r in (meta.get("referenced_works") or [])[:max_per_seed] if r]
        if ref_ids:
            filter_expr = "|".join(ref_ids)
            ref_url = (
                f"https://api.openalex.org/works?filter=openalex:{filter_expr}&per-page={max_per_seed}"
                "&select=id,doi,title,publication_year,cited_by_count,authorships,primary_location,best_oa_location,open_access,is_retracted,abstract_inverted_index"
            )
            data = await _get_json(client, ref_url, timeout=10.0)
            if isinstance(data, dict):
                for work in data.get("results") or []:
                    w_title = " ".join(str(work.get("title") or "").split())
                    if not w_title:
                        continue
                    doi = str(work.get("doi") or "").replace("https://doi.org/", "").strip()
                    w_url = (f"https://doi.org/{doi}" if doi else "") or ((work.get("primary_location") or {}).get("landing_page_url") or str(work.get("id") or ""))
                    if not w_url:
                        continue
                    target_id = _stable_doc_id("OAX", doi or str(work.get("id")) or w_title)
                    edges.append({
                        "source_doc_id": src_doc_id,
                        "target_key": target_id,
                        "target_title": w_title,
                        "target_doi": doi,
                        "target_url": w_url,
                        "target_year": work.get("publication_year"),
                        "relation_type": "backward_ref",
                    })
                    oa_loc = work.get("best_oa_location") or {}
                    pdf_url = (oa_loc.get("pdf_url") or (work.get("open_access") or {}).get("oa_url") or "").strip()
                    authors = [((a.get("author") or {}).get("display_name") or "").strip() for a in (work.get("authorships") or [])[:6]]
                    discovered.append({
                        "doc_id": target_id,
                        "title": w_title,
                        "authors": [a for a in authors if a],
                        "year": work.get("publication_year"),
                        "venue": ((work.get("primary_location") or {}).get("source") or {}).get("display_name", "OpenAlex"),
                        "source_provider": "OpenAlex-Snowball-Ref",
                        "source_type": "paper",
                        "url": w_url,
                        "pdf_url": pdf_url,
                        "doi": doi,
                        "arxiv_id": doi.replace("10.48550/arXiv.", "") if doi.startswith("10.48550/arXiv.") else "",
                        "citation_count": int(work.get("cited_by_count") or 0),
                        "abstract": _reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
                        "integrity_status": "RETRACTED" if work.get("is_retracted") else "ACTIVE",
                        "raw_metadata": {"snowball_role": "backward_ref"},
                    })

        # 2. Forward citations (recent extensions / SOTA evolution)
        cited_by_url = meta.get("cited_by_api_url") or ""
        if cited_by_url:
            sep = "&" if "?" in cited_by_url else "?"
            fwd_url = f"{cited_by_url}{sep}sort=cited_by_count:desc&per-page={max_per_seed}&select=id,doi,title,publication_year,cited_by_count,authorships,primary_location,best_oa_location,open_access,is_retracted,abstract_inverted_index"
            data = await _get_json(client, fwd_url, timeout=10.0)
            if isinstance(data, dict):
                for work in data.get("results") or []:
                    w_title = " ".join(str(work.get("title") or "").split())
                    if not w_title:
                        continue
                    doi = str(work.get("doi") or "").replace("https://doi.org/", "").strip()
                    w_url = (f"https://doi.org/{doi}" if doi else "") or ((work.get("primary_location") or {}).get("landing_page_url") or str(work.get("id") or ""))
                    if not w_url:
                        continue
                    target_id = _stable_doc_id("OAX", doi or str(work.get("id")) or w_title)
                    edges.append({
                        "source_doc_id": src_doc_id,
                        "target_key": target_id,
                        "target_title": w_title,
                        "target_doi": doi,
                        "target_url": w_url,
                        "target_year": work.get("publication_year"),
                        "relation_type": "forward_cite",
                    })
                    oa_loc = work.get("best_oa_location") or {}
                    pdf_url = (oa_loc.get("pdf_url") or (work.get("open_access") or {}).get("oa_url") or "").strip()
                    authors = [((a.get("author") or {}).get("display_name") or "").strip() for a in (work.get("authorships") or [])[:6]]
                    discovered.append({
                        "doc_id": target_id,
                        "title": w_title,
                        "authors": [a for a in authors if a],
                        "year": work.get("publication_year"),
                        "venue": ((work.get("primary_location") or {}).get("source") or {}).get("display_name", "OpenAlex"),
                        "source_provider": "OpenAlex-Snowball-Cite",
                        "source_type": "paper",
                        "url": w_url,
                        "pdf_url": pdf_url,
                        "doi": doi,
                        "arxiv_id": doi.replace("10.48550/arXiv.", "") if doi.startswith("10.48550/arXiv.") else "",
                        "citation_count": int(work.get("cited_by_count") or 0),
                        "abstract": _reconstruct_openalex_abstract(work.get("abstract_inverted_index")),
                        "integrity_status": "RETRACTED" if work.get("is_retracted") else "ACTIVE",
                        "raw_metadata": {"snowball_role": "forward_cite"},
                    })

    return discovered, edges


def deduplicate_and_screen(
    candidates: List[Dict[str, Any]],
    topic: str,
    max_included: int = 48,
    min_relevance: float = 0.16,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], Dict[str, int]]:
    """
    PRISMA screening pass:
    Deduplicates by DOI, arXiv ID, normalized URL, and Jaccard title similarity,
    quarantines retractions cleanly, filters off-topic entries, and prioritizes full-text + high-citation works.
    """
    kws = _topic_keywords(topic)
    seen_dois: Set[str] = set()
    seen_arxiv: Set[str] = set()
    seen_urls: Set[str] = set()
    seen_title_sets: List[Set[str]] = []

    unique_candidates: List[Dict[str, Any]] = []
    dups_removed = 0

    # Sort best-metadata records first so dedup preserves full-text PDF links and citation counts
    def _meta_richness(c: Dict[str, Any]) -> Tuple[int, int, int]:
        return (
            1 if c.get("pdf_url") else 0,
            len(c.get("abstract") or ""),
            int(c.get("citation_count") or 0),
        )

    for cand in sorted(candidates, key=_meta_richness, reverse=True):
        doi = (cand.get("doi") or "").lower().strip()
        arxiv_id = (cand.get("arxiv_id") or "").lower().strip()
        url = (cand.get("url") or "").lower().rstrip("/")
        t_tokens = _normalize_title_tokens(cand.get("title", ""))

        is_dup = False
        if doi and doi in seen_dois:
            is_dup = True
        elif arxiv_id and arxiv_id in seen_arxiv:
            is_dup = True
        elif url and url in seen_urls:
            is_dup = True
        elif t_tokens and any(_jaccard(t_tokens, st) > 0.85 for st in seen_title_sets):
            is_dup = True

        if is_dup:
            dups_removed += 1
            continue

        if doi:
            seen_dois.add(doi)
        if arxiv_id:
            seen_arxiv.add(arxiv_id)
        if url:
            seen_urls.add(url)
        if t_tokens:
            seen_title_sets.append(t_tokens)

        cand["relevance_score"] = _score_relevance(cand, kws)
        unique_candidates.append(cand)

    included: List[Dict[str, Any]] = []
    excluded: List[Dict[str, Any]] = []
    retracted_quarantined = 0
    off_topic_excluded = 0

    # Rank candidates balancing topical relevance, impact, open PDF availability, and failure/negative coverage
    def _rank_key(c: Dict[str, Any]) -> float:
        rel = float(c.get("relevance_score") or 0.0)
        cit_boost = min(0.25, (int(c.get("citation_count") or 0) ** 0.5) / 80.0)
        pdf_boost = 0.12 if c.get("pdf_url") else 0.0
        crit_boost = 0.12 if c.get("integrity_status") == "TERMINATED_STUDY" else 0.0
        return rel + cit_boost + pdf_boost + crit_boost

    for cand in sorted(unique_candidates, key=_rank_key, reverse=True):
        if cand.get("integrity_status") == "RETRACTED":
            cand["prisma_status"] = "EXCLUDED_RETRACTED"
            cand["exclusion_reason"] = cand.get("retraction_notes") or "Retracted publication quarantined."
            excluded.append(cand)
            retracted_quarantined += 1
            continue

        # Always allow critical terminated trials / archived failure repos / Wikipedia if moderately relevant
        eff_min = 0.05 if cand.get("source_type") in ("clinical_trial", "encyclopedia", "dataset") else min_relevance
        if cand["relevance_score"] < eff_min:
            cand["prisma_status"] = "EXCLUDED_OFF_TOPIC"
            cand["exclusion_reason"] = f"Relevance score {cand['relevance_score']:.2f} below threshold {eff_min:.2f}."
            excluded.append(cand)
            off_topic_excluded += 1
            continue

        if len(included) < max_included:
            cand["prisma_status"] = "INCLUDED"
            cand["exclusion_reason"] = ""
            included.append(cand)
        else:
            cand["prisma_status"] = "EXCLUDED_BUDGET_CAP"
            cand["exclusion_reason"] = f"Exceeded source inclusion cap ({max_included})."
            excluded.append(cand)

    prisma = {
        "candidates_found": len(candidates),
        "duplicates_removed": dups_removed,
        "unique_screened": len(unique_candidates),
        "retracted_quarantined": retracted_quarantined,
        "excluded_off_topic": off_topic_excluded,
        "included": len(included),
        "excluded_total": len(excluded),
    }
    return included, excluded, prisma


async def harvest_full_texts(
    client: httpx.AsyncClient,
    vault: ResearchVault,
    run_id: str,
    sources: List[Dict[str, Any]],
    page_budget: int = 280,
    max_pages_per_pdf: int = 35,
    on_progress: Optional[Callable[[int, int, str], Any]] = None,
) -> Tuple[int, int]:
    """
    Download and parse full-text PDFs, JATS XML, READMEs, and technical web articles
    into vault raw_pages up to page_budget, falling back cleanly to structured abstracts
    so every included source remains searchable.
    """
    sem = asyncio.Semaphore(4)
    total_pages = 0
    total_words = 0

    # Prioritize PDF/full-text rich sources first up to budget
    ordered = sorted(
        sources,
        key=lambda s: (
            1 if (s.get("pdf_url") or s.get("raw_metadata", {}).get("full_extract") or s.get("raw_metadata", {}).get("fetch_html")) else 0,
            int(s.get("citation_count") or 0),
        ),
        reverse=True,
    )

    async def _fetch_one(src: Dict[str, Any]) -> Tuple[Dict[str, Any], List[Dict[str, Any]], str]:
        meta = src.get("raw_metadata") or {}
        pdf_url = (src.get("pdf_url") or "").strip()
        src_url = (src.get("url") or "").strip()
        local_path = ""
        parsed_doc = None

        async with sem:
            if meta.get("full_extract"):
                parsed_doc = parse_markdown_or_text(meta["full_extract"], default_heading=src["title"], max_pages=12)
            elif pdf_url:
                try:
                    r = await client.get(pdf_url, timeout=18.0, follow_redirects=True)
                    if r.status_code == 200 and r.content:
                        ctype = (r.headers.get("content-type") or "").lower()
                        if pdf_url.endswith("fullTextXML") or "xml" in ctype or r.content.lstrip().startswith(b"<"):
                            local_path = vault.save_binary_artifact(run_id, src["doc_id"], "xml", r.content)
                            parsed_doc = parse_jats_xml(r.text, max_pages=max_pages_per_pdf)
                        elif pdf_url.lower().endswith(".md") or "markdown" in ctype or "text/plain" in ctype:
                            local_path = vault.save_binary_artifact(run_id, src["doc_id"], "md", r.content)
                            parsed_doc = parse_markdown_or_text(r.text, default_heading=src["title"], max_pages=16)
                        elif "pdf" in ctype or pdf_url.lower().endswith(".pdf") or r.content[:4] == b"%PDF":
                            if len(r.content) <= 25_000_000:
                                local_path = vault.save_binary_artifact(run_id, src["doc_id"], "pdf", r.content)
                                parsed_doc = parse_pdf_bytes(r.content, max_pages=max_pages_per_pdf)
                except Exception:
                    pass
            elif meta.get("fetch_html") and src_url:
                try:
                    r = await client.get(src_url, timeout=12.0, follow_redirects=True)
                    if r.status_code == 200 and r.text and "text/html" in (r.headers.get("content-type") or "").lower():
                        local_path = vault.save_binary_artifact(run_id, src["doc_id"], "html", r.content[:2_000_000])
                        parsed_doc = parse_html_document(r.text, max_pages=12)
                except Exception:
                    pass

        if parsed_doc and parsed_doc.pages:
            page_dicts = [
                {
                    "page_num": p.page_num,
                    "section_type": p.section_type,
                    "heading": p.heading,
                    "text": p.text,
                    "word_count": p.word_count,
                    "tables": p.tables,
                    "equations": p.equations,
                    "sha256": p.sha256,
                }
                for p in parsed_doc.pages
            ]
            return src, page_dicts, local_path

        # Fallback: store rich abstract/metadata summary as page 1 so citation stays inspectable
        abs_txt = (src.get("abstract") or "").strip() or f"{src.get('title', '')} — {src.get('venue', '')}"
        fallback_doc = parse_markdown_or_text(abs_txt, default_heading="Abstract & Record", max_pages=2)
        if fallback_doc.pages:
            fallback_doc.pages[0].section_type = "abstract"
            page_dicts = [
                {
                    "page_num": p.page_num,
                    "section_type": p.section_type,
                    "heading": p.heading,
                    "text": p.text,
                    "word_count": p.word_count,
                    "tables": p.tables,
                    "equations": p.equations,
                    "sha256": p.sha256,
                }
                for p in fallback_doc.pages
            ]
            return src, page_dicts, local_path
        return src, [], local_path

    # Execute in small chunks so page_budget stops downloads early without wasting bandwidth
    batch_size = 6
    for i in range(0, len(ordered), batch_size):
        chunk_srcs = ordered[i:i + batch_size]
        if total_pages >= page_budget:
            # Remaining included sources still keep their abstract page cleanly without downloading PDFs
            for s in chunk_srcs:
                s_abs = (s.get("abstract") or "").strip() or s.get("title", "")
                pdoc = parse_markdown_or_text(s_abs, default_heading="Abstract", max_pages=1)
                if pdoc.pages:
                    pdoc.pages[0].section_type = "abstract"
                    vault.save_raw_pages(run_id, s["doc_id"], [{
                        "page_num": 1,
                        "section_type": "abstract",
                        "heading": "Abstract",
                        "text": pdoc.pages[0].text,
                        "word_count": pdoc.pages[0].word_count,
                        "tables": [],
                        "equations": [],
                        "sha256": pdoc.pages[0].sha256,
                    }])
                    total_pages += 1
                    total_words += pdoc.pages[0].word_count
            continue

        results = await asyncio.gather(*[_fetch_one(s) for s in chunk_srcs])
        for src, pages_list, local_path in results:
            if local_path:
                src["local_artifact_path"] = local_path
                vault.upsert_sources(run_id, [src])
            if pages_list:
                vault.save_raw_pages(run_id, src["doc_id"], pages_list)
                total_pages += len(pages_list)
                total_words += sum(p["word_count"] for p in pages_list)
        if on_progress:
            res_cb = on_progress(total_pages, page_budget, f"Parsed {total_pages} pages across {min(i + batch_size, len(ordered))} sources")
            if asyncio.iscoroutine(res_cb):
                await res_cb

    return total_pages, total_words


async def crawl_and_ingest_topic(
    vault: ResearchVault,
    run_id: str,
    topic: str,
    query_variants: Optional[Dict[str, str]] = None,
    depth_tier: str = "standard",
    on_progress: Optional[Callable[[int, int, str], Any]] = None,
) -> Dict[str, Any]:
    """Full Phase 1-3 discovery pipeline: multi-source search -> PRISMA -> snowballing -> full-text harvest."""
    preset = DEPTH_PRESETS.get(depth_tier, DEPTH_PRESETS["standard"])
    kws = _topic_keywords(topic)
    short_q = " ".join(kws[:5]) if kws else topic
    qv = query_variants or {}
    survey_q = qv.get("survey_query") or f"{short_q} survey review"
    failure_q = qv.get("failure_query") or f"{short_q} limitations failed challenges"
    impl_q = qv.get("implementation_query") or f"{short_q} benchmark dataset implementation"
    is_biomed = any(h in topic.lower() for h in _BIO_MED_HINTS)

    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}) as client:
        tasks = [
            _fetch_openalex(client, short_q, per_page=22, sort_by_cit=False),
            _fetch_openalex(client, survey_q, per_page=14, sort_by_cit=True),
            _fetch_semantic_scholar(client, short_q, limit=15),
            _fetch_arxiv(client, short_q, max_results=16),
            _fetch_arxiv(client, failure_q, max_results=8),
            _fetch_crossref(client, short_q, rows=12),
            _fetch_europepmc(client, short_q, page_size=12 if is_biomed else 6),
            _fetch_github(client, short_q, per_page=8),
            _fetch_huggingface_datasets(client, impl_q, limit=5),
            _fetch_wikipedia_full(client, short_q, limit=3),
            _fetch_duckduckgo_web(client, failure_q, limit=6),
            _fetch_duckduckgo_web(client, f"{short_q} engineering architecture", limit=6),
        ]
        if is_biomed:
            tasks.append(_fetch_clinical_trials(client, short_q, page_size=8))

        batches = await asyncio.gather(*tasks, return_exceptions=True)
        all_candidates: List[Dict[str, Any]] = []
        for b in batches:
            if isinstance(b, list):
                all_candidates.extend(b)

        # First screen to identify highest-impact seeds for backward + forward citation snowballing
        initial_inc, _, _ = deduplicate_and_screen(
            list(all_candidates), topic, max_included=preset["max_included_sources"]
        )
        oa_seeds = [
            s for s in initial_inc
            if s.get("source_provider") == "OpenAlex" and s.get("raw_metadata", {}).get("openalex_id")
        ][:preset["snowball_seeds"]]

        snowball_works: List[Dict[str, Any]] = []
        citation_edges: List[Dict[str, Any]] = []
        if oa_seeds:
            snowball_works, citation_edges = await _snowball_openalex_citations(client, oa_seeds, max_per_seed=4)
            all_candidates.extend(snowball_works)
            vault.save_citation_edges(run_id, citation_edges)

        included, excluded, prisma = deduplicate_and_screen(
            all_candidates,
            topic,
            max_included=preset["max_included_sources"],
        )
        prisma["snowball_discovered"] = len(snowball_works)
        prisma["citation_edges"] = len(citation_edges)

        vault.upsert_sources(run_id, included + excluded)
        vault.update_run_progress(run_id, progress_stage="harvesting_full_text", prisma=prisma)

        total_pages, total_words = await harvest_full_texts(
            client,
            vault,
            run_id,
            included,
            page_budget=preset["page_budget"],
            max_pages_per_pdf=preset["max_pages_per_pdf"],
            on_progress=on_progress,
        )

    vault.update_run_progress(run_id, progress_stage="full_text_indexed", prisma=prisma)
    return {
        "included_sources": included,
        "excluded_sources": excluded,
        "prisma": prisma,
        "total_pages_indexed": total_pages,
        "total_words_indexed": total_words,
        "citation_edges_count": len(citation_edges),
    }
