"""
Full-Text Multi-Format Document Parser & Section Classifier
Extracts page-numbered text, section boundaries, tables, and equations from
PDFs (PyMuPDF / pypdf), JATS XML (EuropePMC), HTML articles/docs, and Markdown READMEs.
"""
import hashlib
import io
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class ParsedPage:
    page_num: int
    section_type: str
    heading: str
    text: str
    word_count: int
    sha256: str
    tables: List[str] = field(default_factory=list)
    equations: List[str] = field(default_factory=list)


@dataclass
class ParsedDocument:
    pages: List[ParsedPage]
    page_count: int
    total_words: int
    sections_summary: Dict[str, int]
    extracted_tables: List[str]
    extracted_equations: List[str]
    raw_full_text: str


SECTION_PATTERNS: List[Tuple[str, Tuple[str, ...]]] = [
    ("future_work", ("future work", "future direction", "future scope", "open problem", "open challenge", "next steps")),
    ("limitations", ("limitation", "threats to validity", "failure mode", "failure case", "why stopped", "negative result", "drawback", "pitfall", "deprecated", "abandoned")),
    ("references", ("references", "bibliography", "works cited")),
    ("experiments_setup", ("experimental setup", "experiment setup", "implementation detail", "hyperparameter", "dataset", "evaluation protocol", "training detail", "ablation setup")),
    ("methodology", ("methodology", "method", "architecture", "proposed framework", "proposed approach", "algorithm", "mathematical formulation", "problem formulation", "system design")),
    ("results", ("experimental result", "results", "benchmark", "quantitative evaluation", "performance comparison", "ablation study", "empirical evaluation")),
    ("discussion", ("discussion", "error analysis", "qualitative analysis", "implications")),
    ("related_work", ("related work", "background", "literature review", "prior art", "historical", "evolution")),
    ("conclusion", ("conclusion", "concluding remarks", "summary and conclusion")),
    ("introduction", ("1. introduction", "i. introduction", "introduction", "motivation", "overview")),
    ("abstract", ("abstract", "summary")),
]

_HEADING_RE = re.compile(
    r"^(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?([A-Z][A-Za-z0-9\s,&/\-:]{2,64})$"
)


def _normalize_text(raw: str) -> str:
    txt = unicodedata.normalize("NFKC", raw or "")
    txt = txt.replace("\x00", "")
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in txt.splitlines()]
    # Collapse excess blank lines while preserving paragraph spacing
    cleaned: List[str] = []
    blank_streak = 0
    for ln in lines:
        if not ln:
            blank_streak += 1
            if blank_streak <= 1:
                cleaned.append("")
        else:
            blank_streak = 0
            cleaned.append(ln)
    return "\n".join(cleaned).strip()


def _detect_heading(text: str) -> str:
    for line in text.splitlines()[:12]:
        s = line.strip()
        if not s or len(s) > 80:
            continue
        if s.startswith("#"):
            return s.lstrip("# ").strip()
        low = s.lower()
        for _, keys in SECTION_PATTERNS:
            if any(low == k or low.startswith(f"{k}") and len(low) <= len(k) + 14 for k in keys):
                return s
        if _HEADING_RE.match(s) and len(s.split()) <= 8:
            return s
    return ""


def classify_section_type(
    text: str,
    heading: str = "",
    page_num: int = 1,
    total_pages: int = 1,
    prev_section: str = "body",
) -> str:
    """Classify a document page or block into researcher-oriented semantic sections."""
    probe = f"{heading}\n{text[:450]}".lower()
    head_low = heading.lower().strip()

    for sec_name, keywords in SECTION_PATTERNS:
        if any(k in head_low for k in keywords):
            return sec_name

    # Check body opening signals
    for sec_name, keywords in SECTION_PATTERNS:
        for k in keywords:
            if re.search(rf"(?:^|\n)\s*(?:\d+(?:\.\d+)*\.?\s+)?{re.escape(k)}\b", probe):
                return sec_name

    # Heuristic for dense trailing reference pages
    if page_num >= max(2, int(total_pages * 0.72)):
        cite_lines = len(re.findall(r"(?:^|\n)\s*(?:\[\d+\]|\d+\.)\s+[A-Z]", text))
        if cite_lines >= 5 or prev_section == "references":
            return "references"

    if page_num == 1 and "abstract" in probe[:600]:
        return "abstract"

    if prev_section and prev_section not in ("abstract", "references"):
        return prev_section
    return "body"


def extract_tables_and_equations(text: str) -> Tuple[List[str], List[str]]:
    """Extract lightweight table captions/snippets and formula lines from extracted text."""
    tables: List[str] = []
    equations: List[str] = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if re.match(r"^(?:Table|TABLE)\s+\d+[:.\s]", s) or (s.startswith("|") and s.count("|") >= 3):
            if len(tables) < 8:
                tables.append(s[:220])
        if (
            ("$$" in s or "\\frac" in s or "\\sum" in s or "arg min" in s.lower() or "argmax" in s.lower())
            or (re.search(r"[A-Za-z_]\w*\s*=\s*[^=]{4,80}", s) and any(sym in s for sym in ("/", "+", "*", "∑", "∫", "log", "exp", "O(")))
        ):
            if len(s) <= 220 and len(equations) < 10:
                equations.append(s)
    return tables, equations


def _build_parsed_document(raw_blocks: List[Tuple[str, str]]) -> ParsedDocument:
    """Convert raw (heading_hint, page_text) tuples into a structured ParsedDocument."""
    pages: List[ParsedPage] = []
    sections_summary: Dict[str, int] = {}
    all_tables: List[str] = []
    all_equations: List[str] = []
    prev_sec = "abstract"
    total_pages = max(1, len(raw_blocks))

    for idx, (hint_heading, raw_txt) in enumerate(raw_blocks, start=1):
        norm = _normalize_text(raw_txt)
        if not norm:
            continue
        heading = (hint_heading or _detect_heading(norm))[:120]
        sec_type = classify_section_type(norm, heading=heading, page_num=idx, total_pages=total_pages, prev_section=prev_sec)
        prev_sec = sec_type
        tables, eqs = extract_tables_and_equations(norm)
        words = len(norm.split())
        sha = hashlib.sha256(norm.encode("utf-8")).hexdigest()[:16]
        pages.append(ParsedPage(
            page_num=idx,
            section_type=sec_type,
            heading=heading or f"Page {idx}",
            text=norm,
            word_count=words,
            sha256=sha,
            tables=tables,
            equations=eqs,
        ))
        sections_summary[sec_type] = sections_summary.get(sec_type, 0) + 1
        all_tables.extend(tables[:3])
        all_equations.extend(eqs[:3])

    full_text = "\n\n".join(p.text for p in pages)
    return ParsedDocument(
        pages=pages,
        page_count=len(pages),
        total_words=sum(p.word_count for p in pages),
        sections_summary=sections_summary,
        extracted_tables=all_tables[:25],
        extracted_equations=all_equations[:25],
        raw_full_text=full_text,
    )


def parse_pdf_bytes(raw_bytes: bytes, max_pages: int = 60) -> ParsedDocument:
    """Extract page-numbered text cleanly from PDF bytes using PyMuPDF (fallback pypdf)."""
    if not raw_bytes:
        return _build_parsed_document([])

    blocks: List[Tuple[str, str]] = []
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz

        with fitz.open(stream=raw_bytes, filetype="pdf") as doc:
            for i, page in enumerate(doc):
                if i >= max_pages:
                    break
                txt = page.get_text("text") or ""
                if txt.strip():
                    blocks.append(("", txt))
        if blocks:
            return _build_parsed_document(blocks)
    except Exception:
        blocks = []

    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(raw_bytes))
        for i, page in enumerate(reader.pages):
            if i >= max_pages:
                break
            txt = page.extract_text() or ""
            if txt.strip():
                blocks.append(("", txt))
    except Exception:
        pass

    return _build_parsed_document(blocks)


def _paginate_sections(section_chunks: List[Tuple[str, str]], words_per_page: int = 450, max_pages: int = 60) -> ParsedDocument:
    """Pack heading-annotated blocks into ~450-word synthetic pages preserving headings."""
    blocks: List[Tuple[str, str]] = []
    for heading, body in section_chunks:
        words = (body or "").split()
        if not words:
            continue
        if len(words) <= words_per_page:
            blocks.append((heading, body))
        else:
            for start in range(0, len(words), words_per_page):
                if len(blocks) >= max_pages:
                    break
                part = " ".join(words[start:start + words_per_page])
                blocks.append((heading, part))
        if len(blocks) >= max_pages:
            break
    return _build_parsed_document(blocks)


def parse_jats_xml(xml_text: str, words_per_page: int = 450, max_pages: int = 60) -> ParsedDocument:
    """Parse EuropePMC / PubMed Central JATS XML cleanly with exact section hierarchy."""
    if not xml_text:
        return _build_parsed_document([])
    try:
        from bs4 import BeautifulSoup

        try:
            soup = BeautifulSoup(xml_text, "lxml-xml")
        except Exception:
            soup = BeautifulSoup(xml_text, "html.parser")

        section_chunks: List[Tuple[str, str]] = []
        abs_el = soup.find("abstract")
        if abs_el:
            abs_txt = " ".join(abs_el.get_text(" ", strip=True).split())
            if abs_txt:
                section_chunks.append(("Abstract", abs_txt))

        body = soup.find("body") or soup
        for sec in body.find_all("sec", recursive=False) or body.find_all("sec"):
            title_el = sec.find("title")
            heading = title_el.get_text(" ", strip=True) if title_el else "Body"
            paras = [p.get_text(" ", strip=True) for p in sec.find_all("p")]
            txt = "\n".join(p for p in paras if p)
            if not txt:
                txt = sec.get_text(" ", strip=True)
            if txt:
                section_chunks.append((heading, txt))

        if not section_chunks:
            fallback = " ".join(soup.get_text(" ", strip=True).split())
            if fallback:
                section_chunks.append(("Article Body", fallback))

        return _paginate_sections(section_chunks, words_per_page=words_per_page, max_pages=max_pages)
    except Exception:
        return parse_markdown_or_text(xml_text, default_heading="XML Content", words_per_page=words_per_page, max_pages=max_pages)


def parse_html_document(html_text: str, words_per_page: int = 450, max_pages: int = 40) -> ParsedDocument:
    """Extract clean article text, headings, and tables from web pages and documentation."""
    if not html_text:
        return _build_parsed_document([])
    try:
        from bs4 import BeautifulSoup

        try:
            soup = BeautifulSoup(html_text, "lxml")
        except Exception:
            soup = BeautifulSoup(html_text, "html.parser")

        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "aside", "form"]):
            tag.decompose()

        main_root = soup.find("article") or soup.find("main") or soup.find(id="mw-content-text") or soup.body or soup
        section_chunks: List[Tuple[str, str]] = []
        current_heading = ""
        buf: List[str] = []

        for elem in main_root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "table"]):
            if elem.name in ("h1", "h2", "h3", "h4"):
                if buf:
                    section_chunks.append((current_heading or "Overview", "\n".join(buf)))
                    buf = []
                current_heading = elem.get_text(" ", strip=True)
            elif elem.name == "table":
                rows = []
                for tr in elem.find_all("tr")[:15]:
                    cells = [c.get_text(" ", strip=True) for c in tr.find_all(["th", "td"])]
                    if cells:
                        rows.append("| " + " | ".join(cells) + " |")
                if rows:
                    buf.append("\n".join(rows))
            else:
                txt = elem.get_text(" ", strip=True)
                if txt and len(txt) > 20:
                    buf.append(txt)

        if buf:
            section_chunks.append((current_heading or "Body", "\n".join(buf)))

        if not section_chunks:
            fallback = " ".join(main_root.get_text(" ", strip=True).split())
            if fallback:
                section_chunks.append(("Web Article", fallback))

        return _paginate_sections(section_chunks, words_per_page=words_per_page, max_pages=max_pages)
    except Exception:
        cleaned = re.sub(r"<[^>]+>", " ", html_text)
        return parse_markdown_or_text(cleaned, default_heading="Web Page", words_per_page=words_per_page, max_pages=max_pages)


def parse_markdown_or_text(
    text: str,
    default_heading: str = "Documentation",
    words_per_page: int = 450,
    max_pages: int = 40,
) -> ParsedDocument:
    """Split Markdown READMEs or plain text by headings and paginate into researcher pages."""
    if not text or not text.strip():
        return _build_parsed_document([])

    section_chunks: List[Tuple[str, str]] = []
    cur_heading = default_heading
    buf: List[str] = []
    for line in text.splitlines():
        if re.match(r"^\s*#{1,4}\s+\S", line):
            if buf:
                section_chunks.append((cur_heading, "\n".join(buf)))
                buf = []
            cur_heading = line.lstrip("# ").strip()
        else:
            buf.append(line)
    if buf:
        section_chunks.append((cur_heading, "\n".join(buf)))

    return _paginate_sections(section_chunks, words_per_page=words_per_page, max_pages=max_pages)
