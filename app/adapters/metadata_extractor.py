"""Pluggable PDF manuscript metadata extractor and zero-cost local implementation."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import io
import math
import re
from typing import Literal

from pypdf import PdfReader

from app.adapters.similarity import (
    ENGLISH_STOPWORDS,
    build_tfidf_vector,
    compute_idf,
    cosine_similarity,
    tokenize_raw_words,
    tokenize_words,
)

ExtractionMethod = Literal["section_parser", "tfidf_extractive_summary"]

_ABSTRACT_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+|[IVX]+)\.?\s+)?(?:abstract|summary)\s*(?:[:.\-\u2013\u2014]\s*(.*))?$",
    re.IGNORECASE,
)
_KEYWORDS_HEADING_RE = re.compile(
    r"^\s*(?:key\s*words|index\s+terms)\s*(?:[:.\-\u2013\u2014]\s*(.*))?$",
    re.IGNORECASE,
)
_SECTION_STOP_RE = re.compile(
    r"^\s*(?:"
    r"(?:key\s*words|index\s+terms|ccs\s+concepts|acm\s+reference\s+format)\b|"
    r"(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?(?:introduction|background|overview|motivation|"
    r"related\s+work|methodology|methods|materials\s+and\s+methods|results|discussion|"
    r"conclusion|conclusions|references|bibliography|acknowledg(?:e)?ments)\b"
    r")",
    re.IGNORECASE,
)
_REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+|[IVX]+)\.?\s+)?(?:references|bibliography)\s*:?\s*$",
    re.IGNORECASE,
)
_EMAIL_OR_URL_RE = re.compile(r"(@|https?://|www\.|orcid\.org|\b\d{4}-\d{4}-\d{4}-\d{3}[0-9X]\b)", re.IGNORECASE)
_PAGE_OR_NUMBER_ONLY_RE = re.compile(
    r"^(?:(?:page|pp?\.?)\s*)?\d+(?:\s*(?:/|of|\.\.|-|\u2013)\s*\d+)?$",
    re.IGNORECASE,
)
_GENERIC_PDF_TITLE_RE = re.compile(
    r"^(?:untitled|document\d*|microsoft\s+word\b.*|slide\s*\d*|latex\s+document|.*\.(?:pdf|docx?|tex|rtf))$",
    re.IGNORECASE,
)
_PUBLISHER_ID_TITLE_RE = re.compile(
    r"^(?:"
    r"(?:doi\s*:?\s*)?10\.\d{4,9}/\S+|"
    r"arxiv\s*:\s*\S+(?:\s+\[[^\]]+\])?|"
    r"(?:pmid|pmcid|issn|eissn|isbn)\s*:?\s*[\dX-]+|"
    r"[a-z]{2,12}\.\d{3,}(?:[._-]\w+)*(?:\s+\d+\s*(?:\.\.|-|\u2013)\s*\d+)?|"
    r"\S+\s+\d+\s*\.\.\s*\d+|"
    r"(?=[A-Za-z0-9._-]*\d)(?=[A-Za-z0-9._-]*[._-])[A-Za-z0-9._-]+"
    r")$",
    re.IGNORECASE,
)
_RUNNING_HEADER_RE = re.compile(
    r"^(?:"
    r".+\s\|\s.+|"
    r"(?:vol(?:ume)?\.?\s*\d+|issue\s*\d+|no\.?\s*\d+)(?:[\s,;:\-\u2013()]+(?:vol(?:ume)?\.?\s*\d+|issue\s*\d+|no\.?\s*\d+|pp?\.?\s*\d+(?:\s*(?:-|\u2013|\.\.)\s*\d+)?|\d{4}))*|"
    r"(?:open\s+access|research\s+article|original\s+(?:research\s+)?article|review\s+article|"
    r"short\s+communication|brief\s+report|letter\s+to\s+the\s+editor|case\s+report|"
    r"technical\s+note|perspective|commentary|preprint)|"
    r"(?:published|received|accepted|revised|available\s+online|citation)\s*:.*|"
    r"(?:copyright\b|\u00a9)[\s:].*"
    r")$",
    re.IGNORECASE,
)
_KEYWORD_SPLIT_RE = re.compile(r"[,;\u2022\u00b7|\n]+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+")

_MAX_TITLE_LENGTH = 500
_MAX_ABSTRACT_LENGTH = 20000
_MAX_KEYWORDS = 20
_MAX_FALLBACK_KEYWORDS = 5
_MAX_KEYWORD_BODY_SENTENCES = 30
_MAX_EXTRACTIVE_SENTENCES = 4
_REDUNDANCY_COSINE_THRESHOLD = 0.75

_KEYWORD_BOILERPLATE_TERMS: frozenset[str] = frozenset(
    {
        "abstract",
        "accepted",
        "access",
        "acknowledgement",
        "acknowledgements",
        "acknowledgment",
        "acknowledgments",
        "also",
        "although",
        "among",
        "analysis",
        "appendix",
        "approach",
        "article",
        "articles",
        "arxiv",
        "attribution",
        "author",
        "authors",
        "available",
        "background",
        "based",
        "bibliography",
        "case",
        "cases",
        "citation",
        "college",
        "commons",
        "conclusion",
        "conclusions",
        "copyright",
        "corresponding",
        "creative",
        "data",
        "demonstrate",
        "demonstrates",
        "department",
        "different",
        "discussion",
        "doi",
        "edu",
        "email",
        "evaluate",
        "evaluates",
        "evaluation",
        "example",
        "experiment",
        "experimental",
        "experiments",
        "fig",
        "figure",
        "figures",
        "first",
        "five",
        "four",
        "furthermore",
        "high",
        "http",
        "https",
        "including",
        "index",
        "institute",
        "introduction",
        "issue",
        "journal",
        "keywords",
        "laboratory",
        "large",
        "license",
        "low",
        "manuscript",
        "many",
        "materials",
        "method",
        "methodology",
        "methods",
        "moreover",
        "motivation",
        "new",
        "number",
        "one",
        "online",
        "open",
        "org",
        "overview",
        "page",
        "pages",
        "paper",
        "papers",
        "pdf",
        "plos",
        "present",
        "presented",
        "presents",
        "propose",
        "proposed",
        "published",
        "received",
        "reference",
        "references",
        "related",
        "research",
        "result",
        "results",
        "school",
        "second",
        "section",
        "sections",
        "several",
        "show",
        "shown",
        "shows",
        "small",
        "studies",
        "study",
        "summary",
        "table",
        "tables",
        "terms",
        "therefore",
        "third",
        "three",
        "time",
        "two",
        "university",
        "used",
        "using",
        "various",
        "vol",
        "volume",
        "well",
        "whereas",
        "within",
        "work",
        "www",
    }
)


@dataclass(frozen=True)
class ExtractedManuscriptMetadata:
    """Structured bibliographic metadata extracted from a searchable manuscript PDF."""

    title: str | None
    abstract: str | None
    keywords: list[str] = field(default_factory=list)
    extraction_method: ExtractionMethod = "section_parser"
    confidence: float = 0.0
    warnings: list[str] = field(default_factory=list)
    extracted_word_count: int = 0
    keywords_from_fallback: bool = False


class DocumentMetadataExtractor(ABC):
    """Abstract interface for extracting bibliographic metadata from validated PDFs."""

    @abstractmethod
    def extract(self, pdf_bytes: bytes, extracted_text: str) -> ExtractedManuscriptMetadata:
        """Extract title, abstract, and keywords from PDF bytes and extracted plain text."""


def _normalize_whitespace(text: str) -> str:
    return " ".join(text.split()).strip()


def _is_junk_title_or_running_header(text: str) -> bool:
    """Return True when a candidate title is a generic placeholder, publisher ID, or running header."""
    return bool(
        _GENERIC_PDF_TITLE_RE.match(text)
        or _PAGE_OR_NUMBER_ONLY_RE.match(text)
        or _PUBLISHER_ID_TITLE_RE.match(text)
        or _RUNNING_HEADER_RE.match(text)
        or _EMAIL_OR_URL_RE.search(text)
    )


def _extract_pdf_metadata_title(pdf_bytes: bytes) -> str | None:
    """Read a non-generic /Title property from the PDF info dictionary if available."""
    if not pdf_bytes:
        return None
    try:
        reader = PdfReader(io.BytesIO(pdf_bytes))
        metadata = reader.metadata
        raw_title = getattr(metadata, "title", None) if metadata is not None else None
    except Exception:
        return None

    if not isinstance(raw_title, str):
        return None
    cleaned = _normalize_whitespace(raw_title)
    if len(cleaned) < 4 or len(cleaned) > _MAX_TITLE_LENGTH:
        return None
    if _is_junk_title_or_running_header(cleaned):
        return None
    return cleaned


def _extract_header_title(lines: list[str]) -> str | None:
    """Infer a manuscript title from leading document lines before the Abstract/Introduction."""
    candidate_lines: list[str] = []
    for raw_line in lines[:25]:
        line = _normalize_whitespace(raw_line)
        if not line:
            if candidate_lines:
                break
            continue
        if _ABSTRACT_HEADING_RE.match(line) or _KEYWORDS_HEADING_RE.match(line) or _SECTION_STOP_RE.match(line):
            break
        if _is_junk_title_or_running_header(line):
            if candidate_lines:
                break
            continue
        if len(line) < 4:
            if candidate_lines:
                break
            continue
        # Stop if a line looks like an author/affiliation line after we already captured a title.
        if candidate_lines and (
            re.search(r"\b(?:university|institute|department|college|laboratory|school\s+of|dr\.|prof\.)\b", line, re.IGNORECASE)
            or "," in line
        ):
            break
        candidate_lines.append(line)
        if len(candidate_lines) >= 2 or len(" ".join(candidate_lines)) >= 120:
            break

    if not candidate_lines:
        return None

    joined = _normalize_whitespace(" ".join(candidate_lines))
    if len(joined) < 4 or _is_junk_title_or_running_header(joined):
        return None
    return joined[:_MAX_TITLE_LENGTH]


def _parse_abstract_section(lines: list[str]) -> str | None:
    """Extract text following an explicit Abstract or Summary heading."""
    in_abstract = False
    collected: list[str] = []

    for raw_line in lines:
        line = _normalize_whitespace(raw_line)
        if not in_abstract:
            match = _ABSTRACT_HEADING_RE.match(line)
            if match:
                in_abstract = True
                inline_text = _normalize_whitespace(match.group(1) or "")
                if inline_text:
                    collected.append(inline_text)
            continue

        if not line:
            # Allow a single blank line right after the heading, stop after paragraph text if followed by section.
            if collected:
                continue
            continue

        if _KEYWORDS_HEADING_RE.match(line) or _SECTION_STOP_RE.match(line):
            break

        collected.append(line)
        if sum(len(part) for part in collected) >= _MAX_ABSTRACT_LENGTH:
            break

    if not collected:
        return None
    abstract_text = _normalize_whitespace(" ".join(collected))[:_MAX_ABSTRACT_LENGTH].strip()
    return abstract_text if len(abstract_text) >= 10 else None


def _parse_keywords_section(lines: list[str]) -> list[str]:
    """Extract deduplicated keywords from a Keywords or Index Terms line/block."""
    raw_chunks: list[str] = []
    capturing = False

    for raw_line in lines:
        line = _normalize_whitespace(raw_line)
        if not capturing:
            match = _KEYWORDS_HEADING_RE.match(line)
            if match:
                capturing = True
                inline = _normalize_whitespace(match.group(1) or "")
                if inline:
                    raw_chunks.append(inline)
                    if not inline.endswith((",", ";")):
                        # Check if next line might be a continuation only if it doesn't look like a section heading.
                        continue
            continue

        if not line:
            break
        if _SECTION_STOP_RE.match(line) or _ABSTRACT_HEADING_RE.match(line):
            break
        # Stop continuation if we already captured a complete line that ended cleanly with a period
        # or looks like body prose (long sentence without separators).
        if raw_chunks and raw_chunks[-1].endswith("."):
            break
        if raw_chunks and len(line) > 100 and not any(sep in line for sep in (",", ";", "|", "\u2022")):
            break
        raw_chunks.append(line)
        if len(raw_chunks) >= 3:
            break

    if not raw_chunks:
        return []

    combined = ", ".join(raw_chunks)
    keywords: list[str] = []
    seen: set[str] = set()
    for part in _KEYWORD_SPLIT_RE.split(combined):
        item = _normalize_whitespace(part).strip(" .:-")
        if not item or len(item) > 100:
            continue
        lowered = item.lower()
        if lowered not in seen:
            seen.add(lowered)
            keywords.append(item)
        if len(keywords) >= _MAX_KEYWORDS:
            break
    return keywords


def _extract_candidate_sentences(extracted_text: str) -> list[str]:
    """Split manuscript body text (before References) into clean candidate sentences."""
    body_lines: list[str] = []
    for raw_line in extracted_text.replace("\r\n", "\n").split("\n"):
        line = _normalize_whitespace(raw_line)
        if not line:
            body_lines.append("")
            continue
        if _REFERENCES_HEADING_RE.match(line):
            break
        if _EMAIL_OR_URL_RE.search(line) or _PAGE_OR_NUMBER_ONLY_RE.match(line):
            continue
        body_lines.append(line)

    # Collapse wrapped lines within paragraphs while preserving paragraph boundaries.
    paragraphs: list[str] = []
    current_para: list[str] = []
    for line in body_lines:
        if not line:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
        else:
            current_para.append(line)
    if current_para:
        paragraphs.append(" ".join(current_para))

    sentences: list[str] = []
    for paragraph in paragraphs:
        for fragment in _SENTENCE_SPLIT_RE.split(paragraph):
            cleaned = _normalize_whitespace(fragment)
            if cleaned:
                sentences.append(cleaned)

    substantive = [s for s in sentences if len(tokenize_raw_words(s)) >= 5]
    return substantive if substantive else sentences


def _tfidf_extractive_summary(
    extracted_text: str,
    *,
    max_sentences: int = _MAX_EXTRACTIVE_SENTENCES,
) -> str | None:
    """Select the top 3-4 non-redundant sentences by TF-IDF density in original document order."""
    candidates = _extract_candidate_sentences(extracted_text)
    if not candidates:
        return None

    if len(candidates) <= max_sentences:
        return _normalize_whitespace(" ".join(candidates))[:_MAX_ABSTRACT_LENGTH]

    tokenized = [tokenize_words(sentence, remove_stopwords=True) for sentence in candidates]
    idf = compute_idf(tokenized)
    vectors = [build_tfidf_vector(tokens, idf) for tokens in tokenized]

    scored: list[tuple[float, int]] = []
    total_sentences = len(candidates)
    for idx, (tokens, vec) in enumerate(zip(tokenized, vectors, strict=True)):
        if not vec:
            continue
        # TF-IDF information density normalized by sqrt(length) with a modest early-position bias.
        density = sum(vec.values()) / math.sqrt(len(tokens) + 1.0)
        position_bonus = 1.0 + 0.15 * max(0.0, 1.0 - (idx / max(1, total_sentences)))
        scored.append((density * position_bonus, idx))

    if not scored:
        return _normalize_whitespace(" ".join(candidates[:max_sentences]))[:_MAX_ABSTRACT_LENGTH]

    # Sort deterministically: highest score first, tie-break by original sentence index.
    scored.sort(key=lambda item: (-item[0], item[1]))

    selected_indices: list[int] = []
    for _score, idx in scored:
        vec = vectors[idx]
        is_redundant = any(
            cosine_similarity(vec, vectors[chosen]) >= _REDUNDANCY_COSINE_THRESHOLD
            for chosen in selected_indices
        )
        if is_redundant:
            continue
        selected_indices.append(idx)
        if len(selected_indices) >= max_sentences:
            break

    if not selected_indices:
        selected_indices = [scored[0][1]]

    selected_indices.sort()
    summary = _normalize_whitespace(" ".join(candidates[i] for i in selected_indices))
    return summary[:_MAX_ABSTRACT_LENGTH] if summary else None


def _filter_keyword_tokens(text: str) -> list[str]:
    """Tokenize text for keyword suggestion, removing stopwords, numeric noise, and boilerplate."""
    tokens = tokenize_words(text, remove_stopwords=True, min_length=3)
    return [
        token
        for token in tokens
        if token not in ENGLISH_STOPWORDS
        and token not in _KEYWORD_BOILERPLATE_TERMS
        and sum(ch.isalpha() for ch in token) >= 3
    ]


def _tfidf_keyword_suggestions(
    *,
    title: str | None,
    abstract: str | None,
    extracted_text: str,
) -> list[str]:
    """Extract up to _MAX_FALLBACK_KEYWORDS distinctive non-stopword terms via deterministic TF-IDF."""
    body_sentences = _extract_candidate_sentences(extracted_text)[:_MAX_KEYWORD_BODY_SENTENCES]

    title_tokens = _filter_keyword_tokens(title) if title else []
    abstract_tokens = _filter_keyword_tokens(abstract) if abstract else []
    body_token_lists = [_filter_keyword_tokens(sentence) for sentence in body_sentences]
    body_token_lists = [tokens for tokens in body_token_lists if tokens]

    idf_docs: list[list[str]] = []
    if title_tokens:
        idf_docs.append(title_tokens)
    if abstract_tokens:
        idf_docs.append(abstract_tokens)
    idf_docs.extend(body_token_lists)
    if not idf_docs:
        return []

    idf = compute_idf(idf_docs)

    weighted_tokens: list[str] = []
    first_seen: dict[str, int] = {}

    def _record_tokens(tokens: list[str], weight: int) -> None:
        for token in tokens:
            if token not in first_seen:
                first_seen[token] = len(first_seen)
        for _ in range(weight):
            weighted_tokens.extend(tokens)

    if title_tokens:
        _record_tokens(title_tokens, weight=3)
    if abstract_tokens:
        _record_tokens(abstract_tokens, weight=2)
    for sentence_tokens in body_token_lists:
        _record_tokens(sentence_tokens, weight=1)

    tfidf_vector = build_tfidf_vector(weighted_tokens, idf)
    if not tfidf_vector:
        return []

    ranked = sorted(
        tfidf_vector.items(),
        key=lambda item: (-item[1], first_seen.get(item[0], 10**9), item[0]),
    )
    return [term for term, _score in ranked[:_MAX_FALLBACK_KEYWORDS]]


class LocalDocumentMetadataExtractor(DocumentMetadataExtractor):
    """Zero-cost deterministic extractor combining section parsing with TF-IDF extractive fallback."""

    def extract(self, pdf_bytes: bytes, extracted_text: str) -> ExtractedManuscriptMetadata:
        normalized_text = (extracted_text or "").replace("\r\n", "\n").strip()
        lines = normalized_text.split("\n") if normalized_text else []
        word_count = len(tokenize_raw_words(normalized_text))

        title = _extract_pdf_metadata_title(pdf_bytes) or _extract_header_title(lines)
        explicit_keywords = _parse_keywords_section(lines)
        parsed_abstract = _parse_abstract_section(lines)

        warnings: list[str] = []
        if parsed_abstract is not None:
            abstract = parsed_abstract
            extraction_method: ExtractionMethod = "section_parser"
            confidence = 0.75
        else:
            abstract = _tfidf_extractive_summary(normalized_text)
            extraction_method = "tfidf_extractive_summary"
            confidence = 0.45
            warnings.append(
                "No explicit Abstract section heading was detected; generated an extractive summary from document sentences."
            )

        if title is not None:
            confidence += 0.10
        else:
            warnings.append("Could not reliably detect manuscript title from PDF.")

        keywords_from_fallback = False
        if explicit_keywords:
            keywords = explicit_keywords
            confidence += 0.10
        else:
            keywords = _tfidf_keyword_suggestions(
                title=title,
                abstract=abstract,
                extracted_text=normalized_text,
            )
            if keywords:
                keywords_from_fallback = True
                warnings.append(
                    "No explicit Keywords or Index Terms section was detected; generated suggested keywords via TF-IDF."
                )
            else:
                warnings.append("No explicit Keywords or Index Terms section was detected.")

        if abstract and len(tokenize_raw_words(abstract)) >= 15:
            confidence += 0.04

        if word_count < 50:
            warnings.append(
                "Extracted PDF text is very short; verify that the full manuscript was exported with a searchable text layer."
            )

        return ExtractedManuscriptMetadata(
            title=title,
            abstract=abstract,
            keywords=keywords,
            extraction_method=extraction_method,
            confidence=round(min(0.99, max(0.0, confidence)), 2),
            warnings=warnings,
            extracted_word_count=word_count,
            keywords_from_fallback=keywords_from_fallback,
        )
