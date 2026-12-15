"""Pure-Python stdlib citation and bibliography consistency parser."""

from dataclasses import dataclass, field
import re
from typing import Any

_REF_HEADING_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)*\.?\s+)?(references|bibliography|works\s+cited)\s*:?\s*$",
    re.IGNORECASE,
)
_POST_REF_HEADING_RE = re.compile(
    r"^\s*(?:appendix|supplementary\s+material|acknowledg(?:e)?ments)\b.*$",
    re.IGNORECASE,
)

# Matches bracketed numeric citation groups such as [1], [1, 2], [1-3], [1, 3-5], [1; 2].
_NUMERIC_BRACKET_RE = re.compile(
    r"\[(\s*\d{1,3}(?:\s*(?:[-–—]|,|;)\s*\d{1,3})*\s*)\]"
)
_NUMERIC_RANGE_RE = re.compile(r"^(\d{1,3})\s*[-–—]\s*(\d{1,3})$")

# Matches parenthetical groups that may contain one or more author-year citations separated by ';'.
_PAREN_GROUP_RE = re.compile(r"\(([^()]{4,200})\)")
_AUTHOR_YEAR_ITEM_RE = re.compile(
    r"^(?:(?:see|e\.g\.|cf\.|compare)\s+)?"
    r"([A-Z][A-Za-z'\-]+(?:\s+[A-Z][A-Za-z'\-]+)?)"
    r"(?:\s+(?:et\s+al\.?|(?:&|and)\s+[A-Z][A-Za-z'\-]+))?"
    r",?\s+((?:19|20)\d{2})[a-z]?$"
)

# Numbered bibliography entry start: [1] ..., 1. ..., 1) ...
_NUMBERED_REF_START_RE = re.compile(r"^\s*(?:\[(\d{1,3})\]|(\d{1,3})[.)])\s+(.+)$")

# DOI pattern (supports bare 10.xxxx/..., doi:10.xxxx/..., https://doi.org/10.xxxx/...).
_DOI_RE = re.compile(
    r"(?:https?://(?:dx\.)?doi\.org/|doi:\s*)?(10\.\d{4,9}/[^\s\]\)>,;\"']+)",
    re.IGNORECASE,
)
_PAREN_YEAR_RE = re.compile(r"\(((?:19|20)\d{2})[a-z]?\)")
_ANY_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_LEADING_SURNAME_RE = re.compile(r"^([A-Z][A-Za-z'\-]+)\s*,")
_INITIAL_THEN_SURNAME_RE = re.compile(
    r"^(?:[A-Z]\.\s*)+([A-Z][A-Za-z'\-]+)\b"
)
_GENERIC_FIRST_WORD_RE = re.compile(r"^([A-Z][A-Za-z'\-]+)\b")
_QUOTED_TITLE_RE = re.compile(r"[\"“]([^\"”]{8,300})[\"”]")

_MAX_NUMERIC_RANGE_SPAN = 50
_MIN_REFERENCE_ENTRY_LENGTH = 15


@dataclass(frozen=True)
class ParsedInTextCitation:
    """Single normalized in-text citation extracted from manuscript body text."""

    raw: str
    style: str  # "numeric" | "author_year"
    key: str  # e.g. "1" or "smith_2023"
    display: str  # e.g. "[1]" or "(Smith, 2023)"


@dataclass(frozen=True)
class ParsedReferenceEntry:
    """Single parsed bibliography entry with extracted bibliographic hints."""

    index: int
    label: int | None
    raw_text: str
    doi: str | None = None
    year: int | None = None
    first_author: str | None = None
    title_hint: str | None = None
    journal_hint: str | None = None
    author_year_key: str | None = None
    style: str = "unknown"  # "numeric" | "author_year" | "unknown"


@dataclass(frozen=True)
class UncitedReference:
    """Bibliography entry that is not referenced by any in-text citation."""

    index: int
    label: int | None
    raw_text: str


@dataclass(frozen=True)
class FormatMismatch:
    """Structured citation or bibliography formatting issue."""

    code: str
    message: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CitationParseResult:
    """Full deterministic citation and bibliography consistency parse output."""

    detected_style: str  # "numeric" | "author_year" | "mixed" | "none"
    has_references_section: bool
    in_text_citations: list[ParsedInTextCitation]
    references: list[ParsedReferenceEntry]
    unmatched_in_text_citations: list[str]
    uncited_references: list[UncitedReference]
    format_mismatches: list[FormatMismatch]


def _normalize_doi(raw_doi: str) -> str:
    """Strip trailing punctuation often attached to DOIs in bibliography text."""
    return raw_doi.strip().rstrip(".,;)]}")


def _split_body_and_references(text: str) -> tuple[str, str | None]:
    """Split extracted manuscript text into body text and the References/Bibliography section."""
    lines = text.splitlines()
    ref_heading_idx: int | None = None
    for idx, line in enumerate(lines):
        if _REF_HEADING_RE.match(line):
            ref_heading_idx = idx
            break

    if ref_heading_idx is None:
        return text, None

    body_lines = lines[:ref_heading_idx]
    ref_lines: list[str] = []
    for line in lines[ref_heading_idx + 1 :]:
        if _POST_REF_HEADING_RE.match(line):
            break
        ref_lines.append(line)

    return "\n".join(body_lines), "\n".join(ref_lines)


def _extract_numeric_citations(body_text: str) -> list[ParsedInTextCitation]:
    """Extract numeric in-text citations ([1], [1, 2], [1-3]) from body text."""
    citations: list[ParsedInTextCitation] = []
    for match in _NUMERIC_BRACKET_RE.finditer(body_text):
        raw_group = match.group(0)
        inner = match.group(1)
        parts = re.split(r"[,;]", inner)
        for part in parts:
            token = part.strip()
            if not token:
                continue
            range_match = _NUMERIC_RANGE_RE.match(token)
            if range_match:
                start_num = int(range_match.group(1))
                end_num = int(range_match.group(2))
                if 1 <= start_num < end_num and (end_num - start_num) <= _MAX_NUMERIC_RANGE_SPAN:
                    for num in range(start_num, end_num + 1):
                        citations.append(
                            ParsedInTextCitation(
                                raw=raw_group,
                                style="numeric",
                                key=str(num),
                                display=f"[{num}]",
                            )
                        )
            elif token.isdigit():
                num = int(token)
                if 1 <= num <= 999:
                    citations.append(
                        ParsedInTextCitation(
                            raw=raw_group,
                            style="numeric",
                            key=str(num),
                            display=f"[{num}]",
                        )
                    )
    return citations


def _extract_author_year_citations(body_text: str) -> list[ParsedInTextCitation]:
    """Extract parenthetical author-year citations such as (Smith, 2023) and (Smith et al., 2023)."""
    citations: list[ParsedInTextCitation] = []
    for match in _PAREN_GROUP_RE.finditer(body_text):
        inner = match.group(1).strip()
        segments = [seg.strip() for seg in inner.split(";") if seg.strip()]
        for segment in segments:
            item_match = _AUTHOR_YEAR_ITEM_RE.match(segment)
            if not item_match:
                continue
            surname = item_match.group(1).strip()
            year_str = item_match.group(2).strip()
            surname_key = surname.split()[-1].lower()
            citations.append(
                ParsedInTextCitation(
                    raw=f"({segment})",
                    style="author_year",
                    key=f"{surname_key}_{year_str}",
                    display=f"({surname}, {year_str})",
                )
            )
    return citations


def _strip_reference_label(raw_entry: str) -> str:
    """Strip a leading numeric reference marker ([1], 1., 1)) when present."""
    match = _NUMBERED_REF_START_RE.match(raw_entry)
    return match.group(3).strip() if match else raw_entry


def _extract_entry_metadata(raw_entry: str, *, index: int, label: int | None) -> ParsedReferenceEntry:
    """Parse DOI, year, first author surname, and title/journal hints from a single reference string."""
    cleaned = " ".join(raw_entry.split()).strip()
    body = _strip_reference_label(cleaned) if label is not None else cleaned

    doi_match = _DOI_RE.search(body)
    doi = _normalize_doi(doi_match.group(1)) if doi_match else None

    # Strip DOI/URL suffix before extracting year/title/journal hints to avoid false matches.
    text_no_doi = _DOI_RE.sub("", body).strip().rstrip(".,;")

    year_match = _PAREN_YEAR_RE.search(text_no_doi) or _ANY_YEAR_RE.search(text_no_doi)
    year = int(year_match.group(1)) if year_match else None

    first_author: str | None = None
    surname_match = (
        _LEADING_SURNAME_RE.match(text_no_doi)
        or _INITIAL_THEN_SURNAME_RE.match(text_no_doi)
        or _GENERIC_FIRST_WORD_RE.match(text_no_doi)
    )
    if surname_match:
        first_author = surname_match.group(1).strip()

    title_hint: str | None = None
    journal_hint: str | None = None

    quoted = _QUOTED_TITLE_RE.search(text_no_doi)
    if quoted:
        title_hint = quoted.group(1).strip().rstrip(".")
        after_quote = text_no_doi[quoted.end() :].strip(" .,;:")
        if after_quote:
            journal_hint = after_quote.split(".")[0].strip() or None
    else:
        paren_year = _PAREN_YEAR_RE.search(text_no_doi)
        if paren_year:
            after_year = text_no_doi[paren_year.end() :].strip(" .,;:")
            sentences = [s.strip() for s in after_year.split(".") if s.strip()]
            if sentences:
                title_hint = sentences[0]
            if len(sentences) >= 2:
                journal_hint = sentences[1]
        else:
            sentences = [s.strip() for s in text_no_doi.split(".") if s.strip()]
            if len(sentences) >= 2:
                title_hint = sentences[1]
            if len(sentences) >= 3:
                journal_hint = sentences[2]

    author_year_key = (
        f"{first_author.lower()}_{year}" if first_author and year is not None else None
    )
    style = "numeric" if label is not None else ("author_year" if author_year_key else "unknown")

    return ParsedReferenceEntry(
        index=index,
        label=label,
        raw_text=cleaned,
        doi=doi,
        year=year,
        first_author=first_author,
        title_hint=title_hint,
        journal_hint=journal_hint,
        author_year_key=author_year_key,
        style=style,
    )


def _parse_bibliography_entries(references_text: str) -> list[ParsedReferenceEntry]:
    """Parse individual bibliography entries from the References/Bibliography section."""
    lines = [line.strip() for line in references_text.splitlines()]
    non_empty = [line for line in lines if line]
    if not non_empty:
        return []

    numbered_count = sum(1 for line in non_empty if _NUMBERED_REF_START_RE.match(line))

    raw_entries: list[tuple[int | None, str]] = []
    if numbered_count > 0:
        current_label: int | None = None
        current_parts: list[str] = []
        for line in lines:
            if not line:
                if current_parts:
                    raw_entries.append((current_label, " ".join(current_parts)))
                    current_label = None
                    current_parts = []
                continue
            m = _NUMBERED_REF_START_RE.match(line)
            if m:
                if current_parts:
                    raw_entries.append((current_label, " ".join(current_parts)))
                label_str = m.group(1) or m.group(2)
                current_label = int(label_str)
                current_parts = [line]
            else:
                if current_parts:
                    current_parts.append(line)
                else:
                    current_label = None
                    current_parts = [line]
        if current_parts:
            raw_entries.append((current_label, " ".join(current_parts)))
    else:
        # Unnumbered bibliography: split by blank lines if multi-line paragraphs exist,
        # otherwise treat each non-empty line as an entry.
        has_blank_separators = any(line == "" for line in lines[1:-1]) if len(lines) > 2 else False
        if has_blank_separators:
            current_parts = []
            for line in lines:
                if not line:
                    if current_parts:
                        raw_entries.append((None, " ".join(current_parts)))
                        current_parts = []
                else:
                    current_parts.append(line)
            if current_parts:
                raw_entries.append((None, " ".join(current_parts)))
        else:
            for line in non_empty:
                raw_entries.append((None, line))

    return [
        _extract_entry_metadata(raw_text, index=idx, label=label)
        for idx, (label, raw_text) in enumerate(raw_entries, start=1)
    ]


def _entry_matches_author_year(entry: ParsedReferenceEntry, citation_key: str) -> bool:
    """Return True if a bibliography entry matches a normalized 'surname_year' citation key."""
    if entry.author_year_key == citation_key:
        return True
    surname, _, year_str = citation_key.partition("_")
    if not surname or not year_str.isdigit():
        return False
    if entry.year != int(year_str):
        return False
    # Check author prefix before the year for secondary author formats like "J. Smith (2023)".
    prefix = entry.raw_text.lower().split(year_str)[0]
    return bool(re.search(rf"\b{re.escape(surname)}\b", prefix))


def parse_citations_and_references(extracted_text: str) -> CitationParseResult:
    """Parse in-text citations and bibliography entries and cross-check consistency."""
    text = (extracted_text or "").strip()
    body_text, references_text = _split_body_and_references(text)
    has_references_section = references_text is not None

    numeric_citations = _extract_numeric_citations(body_text)
    author_year_citations = _extract_author_year_citations(body_text)
    in_text_citations = numeric_citations + author_year_citations

    if numeric_citations and author_year_citations:
        detected_style = "mixed"
    elif numeric_citations:
        detected_style = "numeric"
    elif author_year_citations:
        detected_style = "author_year"
    else:
        detected_style = "none"

    references = (
        _parse_bibliography_entries(references_text)
        if references_text is not None
        else []
    )

    format_mismatches: list[FormatMismatch] = []

    if detected_style == "mixed":
        format_mismatches.append(
            FormatMismatch(
                code="mixed_citation_styles",
                message="Manuscript mixes numeric and author-year in-text citation styles.",
                details={
                    "numeric_count": len(numeric_citations),
                    "author_year_count": len(author_year_citations),
                },
            )
        )

    if not has_references_section and in_text_citations:
        format_mismatches.append(
            FormatMismatch(
                code="missing_references_section",
                message="In-text citations were detected, but no References or Bibliography section was found.",
                details={"in_text_citations_count": len(in_text_citations)},
            )
        )

    # Check bibliography numbering integrity (gaps, duplicates, mixed numbered/unnumbered).
    numbered_refs = [ref for ref in references if ref.label is not None]
    if numbered_refs:
        seen_labels: set[int] = set()
        duplicate_labels: list[int] = []
        for ref in numbered_refs:
            assert ref.label is not None
            if ref.label in seen_labels:
                duplicate_labels.append(ref.label)
            seen_labels.add(ref.label)

        if duplicate_labels:
            format_mismatches.append(
                FormatMismatch(
                    code="duplicate_reference_number",
                    message=f"Duplicate reference numbering detected: {sorted(set(duplicate_labels))}.",
                    details={"duplicate_labels": sorted(set(duplicate_labels))},
                )
            )

        max_label = max(seen_labels)
        missing_labels = [n for n in range(1, max_label + 1) if n not in seen_labels]
        if missing_labels:
            format_mismatches.append(
                FormatMismatch(
                    code="numbering_gap",
                    message=f"Reference numbering has gaps (missing: {missing_labels}).",
                    details={"missing_labels": missing_labels},
                )
            )

        if len(numbered_refs) < len(references):
            unnumbered_indices = [ref.index for ref in references if ref.label is None]
            format_mismatches.append(
                FormatMismatch(
                    code="mixed_bibliography_numbering",
                    message="Bibliography mixes numbered and unnumbered reference entries.",
                    details={"unnumbered_indices": unnumbered_indices},
                )
            )

    if detected_style == "numeric" and references and not numbered_refs:
        format_mismatches.append(
            FormatMismatch(
                code="citation_bibliography_style_mismatch",
                message="In-text citations use numeric style, but bibliography entries are unnumbered.",
                details={"references_count": len(references)},
            )
        )

    # Check malformed bibliography entries (too short or missing year).
    for ref in references:
        text_without_label = (
            _strip_reference_label(ref.raw_text) if ref.label is not None else ref.raw_text
        )
        if len(text_without_label) < _MIN_REFERENCE_ENTRY_LENGTH or ref.year is None:
            format_mismatches.append(
                FormatMismatch(
                    code="malformed_reference_entry",
                    message=f"Bibliography entry #{ref.index} appears incomplete or missing a publication year.",
                    details={"index": ref.index, "label": ref.label},
                )
            )

    # Cross-check in-text citations against bibliography entries.
    refs_by_label: dict[int, list[ParsedReferenceEntry]] = {}
    for ref in references:
        if ref.label is not None:
            refs_by_label.setdefault(ref.label, []).append(ref)

    cited_ref_indices: set[int] = set()
    unmatched_in_text: list[str] = []
    seen_unmatched: set[str] = set()

    for citation in in_text_citations:
        matched = False
        if citation.style == "numeric":
            num = int(citation.key)
            if num in refs_by_label:
                for ref in refs_by_label[num]:
                    cited_ref_indices.add(ref.index)
                matched = True
            elif not numbered_refs and 1 <= num <= len(references):
                cited_ref_indices.add(references[num - 1].index)
                matched = True
        elif citation.style == "author_year":
            for ref in references:
                if _entry_matches_author_year(ref, citation.key):
                    cited_ref_indices.add(ref.index)
                    matched = True

        if not matched and citation.display not in seen_unmatched:
            seen_unmatched.add(citation.display)
            unmatched_in_text.append(citation.display)

    uncited_references = [
        UncitedReference(
            index=ref.index,
            label=ref.label,
            raw_text=ref.raw_text,
        )
        for ref in references
        if ref.index not in cited_ref_indices
    ]

    return CitationParseResult(
        detected_style=detected_style,
        has_references_section=has_references_section,
        in_text_citations=in_text_citations,
        references=references,
        unmatched_in_text_citations=unmatched_in_text,
        uncited_references=uncited_references,
        format_mismatches=format_mismatches,
    )
