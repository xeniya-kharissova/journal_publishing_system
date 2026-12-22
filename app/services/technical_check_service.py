"""Automated pre-review technical, scholarly structure, and double-anonymous leak screening."""

from collections import Counter
from dataclasses import dataclass
import io
import json
import math
import re
from typing import Any

from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.plagiarism import LocalPlagiarismProvider, PlagiarismCorpusDocument
from app.adapters.similarity import clamp_similarity_percentage, tokenize_raw_words
from app.adapters.storage import StorageAdapter
from app.core.errors import ForbiddenError
from app.core.orcid import is_valid_orcid
from app.models.journal import AnonymityMode, Journal
from app.models.manuscript import Manuscript, ManuscriptStatus, ManuscriptVersion
from app.models.technical_check import TechnicalCheckReport, TechnicalCheckStatus
from app.models.user import User
from app.schemas.technical_check import (
    TechnicalCheckReportResponse,
    TechnicalCheckRuleResult,
    TechnicalCheckSeverity,
)
from app.services import journal_service, manuscript_service, plagiarism_service

MIN_TECHNICAL_CHECK_WORD_COUNT = 100
DOUBLE_ANONYMOUS_HEADER_CHARS = 1500
REPETITIVE_SENTENCE_MIN_WORDS = 6
REPETITIVE_SENTENCE_MIN_COUNT = 4
LOW_ENTROPY_WINDOW_WORDS = 60
LOW_ENTROPY_WINDOW_STEP = 20
LOW_ENTROPY_MAX_UNIQUE_RATIO = 0.25
LOW_ENTROPY_MAX_BITS = 3.5
PRIOR_REJECTED_SIMILARITY_THRESHOLD = 30.0

_TORTURED_PHRASES: tuple[str, ...] = (
    "counterfeit consciousness",
    "bosom peril",
    "flag to clamor ratio",
    "colossal information",
    "profound neural",
    "arbitrary woodland",
    "irregular timberland",
    "guileless bayes",
    "bolster vector machine",
    "fluffy rationale",
    "hereditary calculation",
    "mean squared blunder",
    "fake neural organization",
)
_TORTURED_PHRASE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (
        phrase,
        re.compile(r"\b" + r"\s+".join(re.escape(part) for part in phrase.split()) + r"\b", re.IGNORECASE),
    )
    for phrase in _TORTURED_PHRASES
)
_SENTENCE_BOUNDARY_RE = re.compile(r"[.!?]+|\n\s*\n")
_RUNNING_HEADER_MAX_ALPHA_WORDS = 18
_RUNNING_HEADER_MIN_UNIQUE_RATIO = 0.5
_BOILERPLATE_MAX_ALPHA_WORDS = 30
_TABLE_LINE_MIN_NUMERIC_TOKENS = 2
_TABLE_LINE_MIN_NUMERIC_RATIO = 0.35

_NON_TERMINAL_ABBREV_RE = re.compile(
    r"(?:\bet\s+al|\bvol|\bno|\bpp|\bp|\bed|\beds|\binc|\bltd|\bdept|\buniv|\bfig|\bfigs|\btab|\bsec)\.$",
    re.IGNORECASE,
)
_BOILERPLATE_STRONG_RE = re.compile(
    r"(?:©|\(c\)\s*\d{4}|\bcopyright\b\s*(?:©|\(c\)|\d{4})|\ball\s+rights\s+reserved\b|"
    r"\be?-?issn\b|\bisbn\b|\bdoi\s*[:/]\s*10\.|doi\.org/10\.|"
    r"\bvol(?:ume)?\.?\s*\d+\b|"
    r"^\s*pp?\.\s*\d+(?:\s*[-–—]\s*\d+)?\s*$|"
    r"\bdownloaded\s+from\s+(?:https?://|\S+\.\S+)|"
    r"\bcreative\s+commons\b|\bcc[\s\-]+by\b|"
    r"\blicensed\s+under\s+(?:a\s+)?(?:creative\s+commons|cc\b)|"
    r"\barxiv:\d{4}\.\d+)",
    re.IGNORECASE,
)
_BOILERPLATE_NON_PROSE_RE = re.compile(
    r"(?:\bopen\s+access\b|\bpreprint\b|\bpublished\s+by\b|\bcopyright\b|"
    r"\bdownloaded\s+from\b|\blicensed\s+under\b|"
    r"(?:^|[|\-—–•·,/]\s*|\s+)page\s+\d+(?:\s+of\s+\d+)?\b)",
    re.IGNORECASE,
)
_SECTION_HEADING_LINE_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?[A-Z][A-Za-z0-9\s,&:/\-]{0,70}$"
)
_HEADER_SEGMENT_SPLIT_RE = re.compile(r"\s*(?:\||—|–|•|·|\s-\s)\s*")
_NUMERIC_CELL_RE = re.compile(
    r"^[+\-−±<>≤≥~≈]?(?:\d+(?:[.,]\d+)*|\.\d+)(?:[eE][+\-−]?\d+)?%?$"
)

_ABSTRACT_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?(?:abstract|summary)\b(?:\s*[:.\-—–])?",
    re.IGNORECASE | re.MULTILINE,
)
_BODY_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:introduction|background|methods?|methodology|materials?\s+and\s+methods?|"
    r"results?|discussion|experiments?|evaluation|conclusion|conclusions)\b(?:\s*[:.\-—–])?",
    re.IGNORECASE | re.MULTILINE,
)
_REFERENCES_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:references|bibliography|works\s+cited|literature\s+cited)\b(?:\s*[:.\-—–])?",
    re.IGNORECASE | re.MULTILINE,
)
_METHODOLOGY_HEADING_RE = re.compile(
    r"^\s*(?:(?:\d+(?:\.\d+)*|[IVX]+)\.?\s+)?"
    r"(?:materials?\s+and\s+methods?|experimental\s+methods?|research\s+methodology|"
    r"study\s+design(?:\s+and\s+methods?)?|methodology|methods?)"
    r"(?:\s*[:.\-—–]\s*.*|\s*)$",
    re.IGNORECASE | re.MULTILINE,
)
_DATA_AVAILABILITY_RE = re.compile(
    r"\b(?:data\s+(?:and\s+(?:code|materials?)\s+)?availability(?:\s+statement)?|"
    r"availability\s+of\s+data(?:\s+and\s+(?:code|materials?))?)\b",
    re.IGNORECASE,
)
_CODE_AVAILABILITY_RE = re.compile(
    r"\b(?:(?:data\s+and\s+)?code\s+availability(?:\s+statement)?|"
    r"software\s+availability(?:\s+statement)?|"
    r"availability\s+of\s+(?:data\s+and\s+)?code)\b",
    re.IGNORECASE,
)
_REPOSITORY_URL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "github",
        re.compile(r"(?:https?://)?(?:www\.)?github\.com/[^\s<>()\[\]{}\"']+", re.IGNORECASE),
    ),
    (
        "zenodo",
        re.compile(
            r"(?:https?://)?(?:(?:www\.)?zenodo\.org/[^\s<>()\[\]{}\"']+|"
            r"(?:dx\.)?doi\.org/10\.5281/zenodo\.[^\s<>()\[\]{}\"']+)",
            re.IGNORECASE,
        ),
    ),
    (
        "osf",
        re.compile(r"(?:https?://)?(?:www\.)?osf\.io/[^\s<>()\[\]{}\"']+", re.IGNORECASE),
    ),
    (
        "figshare",
        re.compile(
            r"(?:https?://)?(?:(?:www\.)?figshare\.com/[^\s<>()\[\]{}\"']+|"
            r"(?:dx\.)?doi\.org/10\.6084/m9\.figshare\.[^\s<>()\[\]{}\"']+)",
            re.IGNORECASE,
        ),
    ),
    (
        "dryad",
        re.compile(
            r"(?:https?://)?(?:(?:www\.)?datadryad\.org/[^\s<>()\[\]{}\"']+|"
            r"(?:dx\.)?doi\.org/10\.5061/dryad\.[^\s<>()\[\]{}\"']+)",
            re.IGNORECASE,
        ),
    ),
)
_P_VALUE_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-/])\b(?P<label>p(?:[\s\-]+values?)?)\s*"
    r"(?P<op><=|>=|[=<>≤≥])\s*"
    r"(?P<val>[+\-−]?(?:\d+\.\d+|\.\d+|\d+)(?:[eE][+\-−]?\d+)?)(?!\w)",
    re.IGNORECASE,
)
_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:dr|prof|professor|mr|mrs|ms|mx|sir|rev)\.?\s+)+",
    re.IGNORECASE,
)
_NAME_SUFFIXES: frozenset[str] = frozenset({"jr", "sr", "ii", "iii", "iv", "phd", "md", "msc", "bsc"})


def _normalize_person_name(raw_name: str) -> str:
    cleaned = " ".join(raw_name.strip().split())
    cleaned = _TITLE_PREFIX_RE.sub("", cleaned).strip()
    return cleaned


def _extract_surname(normalized_name: str) -> str | None:
    tokens = [re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿ'-]", "", tok) for tok in normalized_name.split()]
    tokens = [tok for tok in tokens if tok and tok.lower().rstrip(".") not in _NAME_SUFFIXES]
    if not tokens:
        return None
    surname = tokens[-1]
    return surname if len(surname) >= 3 else None


def _collect_author_identities(
    db: Session,
    *,
    manuscript: Manuscript,
) -> tuple[list[str], list[str], list[str]]:
    """Collect deduplicated author emails, normalized full names, and surnames."""
    emails_seen: set[str] = set()
    emails: list[str] = []
    names_seen: set[str] = set()
    full_names: list[str] = []
    surnames_seen: set[str] = set()
    surnames: list[str] = []

    def _add_identity(name: str | None, email: str | None) -> None:
        if email and email.strip():
            norm_email = email.strip().lower()
            if norm_email not in emails_seen:
                emails_seen.add(norm_email)
                emails.append(norm_email)
        if name and name.strip():
            norm_name = _normalize_person_name(name)
            if norm_name and len(norm_name.split()) >= 2:
                key = norm_name.lower()
                if key not in names_seen:
                    names_seen.add(key)
                    full_names.append(norm_name)
            surname = _extract_surname(norm_name)
            if surname:
                skey = surname.lower()
                if skey not in surnames_seen:
                    surnames_seen.add(skey)
                    surnames.append(surname)

    submitter = manuscript.submitter or db.get(User, manuscript.submitter_id)
    if submitter is not None:
        _add_identity(submitter.full_name, submitter.email)

    for co_author in manuscript.co_authors:
        _add_identity(co_author.full_name, co_author.email)

    return emails, full_names, surnames


def _extract_pdf_author_creator_metadata(
    storage: StorageAdapter | None,
    file_key: str,
) -> dict[str, str]:
    """Read /Author and /Creator properties from the stored PDF if accessible."""
    if storage is None:
        return {}
    try:
        pdf_bytes = storage.read_file(file_key)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        metadata = reader.metadata
        if not metadata:
            return {}
        result: dict[str, str] = {}
        for key, label in (("/Author", "Author"), ("/Creator", "Creator")):
            raw_val = metadata.get(key)
            if raw_val is not None:
                text_val = str(raw_val).strip()
                if text_val:
                    result[label] = text_val
        return result
    except Exception:
        return {}


def _evaluate_double_anonymous_leak_check(
    db: Session,
    *,
    manuscript: Manuscript,
    version: ManuscriptVersion,
    anonymity_mode: str,
    storage: StorageAdapter | None,
) -> TechnicalCheckRuleResult:
    """Check PDF metadata, body emails, and leading header zone for double-anonymous leaks."""
    if anonymity_mode != AnonymityMode.DOUBLE_ANONYMOUS.value:
        return TechnicalCheckRuleResult(
            rule="double_anonymous_leak_check",
            passed=True,
            message=f"Not applicable: journal anonymity mode is '{anonymity_mode}'.",
            details={
                "applicable": False,
                "anonymity_mode": anonymity_mode,
                "leaks": [],
            },
        )

    emails, full_names, surnames = _collect_author_identities(db, manuscript=manuscript)
    leaks: list[dict[str, str]] = []
    seen_leaks: set[tuple[str, str]] = set()

    def _record_leak(source: str, matched_value: str) -> None:
        key = (source, matched_value.lower())
        if key not in seen_leaks:
            seen_leaks.add(key)
            leaks.append({"source": source, "matched_value": matched_value})

    # 1. Inspect PDF document properties (/Author and /Creator).
    pdf_props = _extract_pdf_author_creator_metadata(storage, version.file_key)
    for prop_name, prop_value in pdf_props.items():
        source_key = f"pdf_metadata_{prop_name.lower()}"
        prop_lower = prop_value.lower()
        for email in emails:
            if email in prop_lower:
                _record_leak(source_key, email)
        for full_name in full_names:
            if re.search(rf"\b{re.escape(full_name)}\b", prop_value, re.IGNORECASE):
                _record_leak(source_key, full_name)
        for surname in surnames:
            if re.search(rf"\b{re.escape(surname)}\b", prop_value, re.IGNORECASE):
                _record_leak(source_key, surname)

    extracted_text = version.extracted_text or ""

    # 2. Check exact author/co-author email matches anywhere in extracted_text.
    extracted_lower = extracted_text.lower()
    for email in emails:
        if email in extracted_lower:
            _record_leak("extracted_text_email", email)

    # 3. Check full names and word-boundary surnames strictly within leading header block.
    header_block = extracted_text[:DOUBLE_ANONYMOUS_HEADER_CHARS]
    ref_match = _REFERENCES_HEADING_RE.search(header_block)
    if ref_match is not None:
        header_block = header_block[: ref_match.start()]

    matched_full_name_surnames: set[str] = set()
    for full_name in full_names:
        if re.search(rf"\b{re.escape(full_name)}\b", header_block, re.IGNORECASE):
            _record_leak("header_full_name", full_name)
            surname = _extract_surname(full_name)
            if surname:
                matched_full_name_surnames.add(surname.lower())

    for surname in surnames:
        if surname.lower() in matched_full_name_surnames:
            continue
        if re.search(rf"\b{re.escape(surname)}\b", header_block, re.IGNORECASE):
            _record_leak("header_surname", surname)

    passed = len(leaks) == 0
    return TechnicalCheckRuleResult(
        rule="double_anonymous_leak_check",
        passed=passed,
        message=(
            "No author-identifying metadata, emails, or header-zone names detected."
            if passed
            else f"Detected {len(leaks)} potential double-anonymous identity leak(s)."
        ),
        details={
            "applicable": True,
            "anonymity_mode": anonymity_mode,
            "header_chars_scanned": len(header_block),
            "leaks": leaks,
        },
    )


def _evaluate_methodology_and_reproducibility(
    extracted_text: str,
) -> TechnicalCheckRuleResult:
    """Advisory, non-blocking check for Methodology and Data/Code Availability signals."""
    has_methodology = _METHODOLOGY_HEADING_RE.search(extracted_text) is not None
    has_data_availability = _DATA_AVAILABILITY_RE.search(extracted_text) is not None
    has_code_availability = _CODE_AVAILABILITY_RE.search(extracted_text) is not None

    detected_repositories: list[str] = []
    repository_urls: list[str] = []
    seen_urls: set[str] = set()
    for repo_name, pattern in _REPOSITORY_URL_PATTERNS:
        matches = [m.group(0).rstrip(".,;:!?\"'") for m in pattern.finditer(extracted_text)]
        matches = [url for url in matches if url]
        if matches:
            detected_repositories.append(repo_name)
            for url in matches:
                key = url.lower()
                if key not in seen_urls:
                    seen_urls.add(key)
                    repository_urls.append(url)

    detected_repositories.sort()
    has_reproducibility = (
        has_data_availability or has_code_availability or bool(detected_repositories)
    )

    repro_parts: list[str] = []
    if has_data_availability:
        repro_parts.append("Data Availability")
    if has_code_availability:
        repro_parts.append("Code Availability")
    if detected_repositories:
        repro_parts.append(f"repositories: {', '.join(detected_repositories)}")

    if has_methodology and has_reproducibility:
        message = (
            f"Methodology section and reproducibility signals detected ({'; '.join(repro_parts)})."
        )
    elif has_methodology:
        message = (
            "Methodology section detected; no explicit Data/Code Availability statement or "
            "open-research repository link detected (advisory)."
        )
    elif has_reproducibility:
        message = (
            f"Reproducibility signals detected ({'; '.join(repro_parts)}); no explicit "
            "Methodology heading detected (advisory)."
        )
    else:
        message = (
            "Advisory: no explicit Methodology heading or Data/Code Availability signals detected."
        )

    return TechnicalCheckRuleResult(
        rule="methodology_and_reproducibility",
        passed=True,
        severity=TechnicalCheckSeverity.INFO,
        message=message,
        details={
            "has_methodology_section": has_methodology,
            "has_data_availability": has_data_availability,
            "has_code_availability": has_code_availability,
            "detected_repositories": detected_repositories,
            "repository_urls": repository_urls,
            "has_reproducibility_signals": has_reproducibility,
        },
    )


def _evaluate_statistical_sanity(
    extracted_text: str,
) -> TechnicalCheckRuleResult:
    """Detect mathematically impossible p-values (p < 0 or p > 1.0) as a human-review warning."""
    valid_count = 0
    flagged: list[dict[str, Any]] = []
    seen_flagged: set[str] = set()

    for match in _P_VALUE_RE.finditer(extracted_text):
        raw_expr = " ".join(match.group(0).split())
        label = match.group("label").strip().lower()
        op = match.group("op")
        raw_val = match.group("val").replace("−", "-")
        is_explicit_p_value = len(label) > 1
        has_decimal_or_exp = "." in raw_val or "e" in raw_val.lower()

        try:
            numeric_val = float(raw_val)
        except ValueError:
            continue

        # Skip bare integer math variables like "p = 2" or "p > 1" unless explicitly "p-value".
        if not is_explicit_p_value and not has_decimal_or_exp and numeric_val > 1.0:
            continue
        if not is_explicit_p_value and not has_decimal_or_exp and op == ">" and numeric_val == 1.0:
            continue

        reason: str | None = None
        if numeric_val < 0.0 or (op == "<" and numeric_val == 0.0):
            reason = "p_value_below_zero"
        elif numeric_val > 1.0 or (op == ">" and numeric_val == 1.0):
            reason = "p_value_above_one"

        if reason is not None:
            key = raw_expr.lower()
            if key not in seen_flagged:
                seen_flagged.add(key)
                flagged.append(
                    {
                        "raw": raw_expr,
                        "value": numeric_val,
                        "reason": reason,
                    }
                )
        else:
            valid_count += 1

    if flagged:
        preview = ", ".join(item["raw"] for item in flagged[:5])
        return TechnicalCheckRuleResult(
            rule="statistical_sanity",
            passed=False,
            severity=TechnicalCheckSeverity.WARNING,
            message=(
                f"Detected {len(flagged)} mathematically impossible p-value(s) requiring "
                f"editorial review: {preview}."
            ),
            details={
                "valid_p_value_count": valid_count,
                "flagged_p_values": flagged,
            },
        )

    return TechnicalCheckRuleResult(
        rule="statistical_sanity",
        passed=True,
        severity=TechnicalCheckSeverity.INFO,
        message=(
            f"All {valid_count} detected p-value(s) fall within the valid [0, 1] range."
            if valid_count > 0
            else "No mathematically impossible p-values detected."
        ),
        details={
            "valid_p_value_count": valid_count,
            "flagged_p_values": [],
        },
    )


def _shannon_entropy_bits(tokens: list[str]) -> float:
    total = len(tokens)
    if total == 0:
        return 0.0
    counts = Counter(tokens)
    return -sum((c / total) * math.log2(c / total) for c in counts.values())


@dataclass(frozen=True)
class _ParsedLine:
    index: int
    text: str
    alpha_words: tuple[str, ...]
    ends_with_sentence_punct: bool
    excluded: bool


def _alpha_words(text: str) -> list[str]:
    return [w for w in tokenize_raw_words(text) if any(ch.isalpha() for ch in w)]


def _ends_with_terminal_sentence_punctuation(line: str) -> bool:
    stripped = line.rstrip(" \t\"')]}»”’")
    if not stripped:
        return False
    if stripped.endswith("...") or stripped.endswith("…"):
        return False
    if stripped[-1] not in ".!?":
        return False
    if stripped[-1] == "." and _NON_TERMINAL_ABBREV_RE.search(stripped) is not None:
        return False
    return True


def _is_boilerplate_line(line: _ParsedLine) -> bool:
    if len(line.alpha_words) > _BOILERPLATE_MAX_ALPHA_WORDS:
        return False
    if _BOILERPLATE_STRONG_RE.search(line.text) is not None:
        return True
    if not line.ends_with_sentence_punct and _BOILERPLATE_NON_PROSE_RE.search(line.text) is not None:
        return True
    return False


def _matches_reference_title(
    candidate_words: tuple[str, ...] | list[str],
    candidate_norm: str,
    ref_words: list[str],
    ref_norm: str,
    *,
    min_words: int,
    max_extra_words: int | None = None,
) -> bool:
    if not ref_norm:
        return False
    if candidate_norm == ref_norm:
        return True
    if len(candidate_words) >= min_words and candidate_norm in ref_norm:
        return True
    if len(ref_words) >= min_words and ref_norm in candidate_norm:
        if max_extra_words is None or len(candidate_words) <= len(ref_words) + max_extra_words:
            return True
    return False


def _matches_title_or_journal(
    line: _ParsedLine,
    *,
    title_words: list[str],
    journal_words: list[str],
) -> bool:
    if not line.alpha_words or len(line.alpha_words) > 25:
        return False
    if not title_words and not journal_words:
        return False

    line_norm = " ".join(line.alpha_words)
    title_norm = " ".join(title_words)
    journal_norm = " ".join(journal_words)

    if (title_norm and line_norm == title_norm) or (journal_norm and line_norm == journal_norm):
        return True

    if line.ends_with_sentence_punct:
        return False

    if _matches_reference_title(
        line.alpha_words, line_norm, title_words, title_norm, min_words=3, max_extra_words=8
    ) or _matches_reference_title(
        line.alpha_words, line_norm, journal_words, journal_norm, min_words=2, max_extra_words=8
    ):
        return True

    if _HEADER_SEGMENT_SPLIT_RE.search(line.text) is not None and len(line.alpha_words) <= 20:
        for segment in _HEADER_SEGMENT_SPLIT_RE.split(line.text):
            seg_words = _alpha_words(segment)
            if len(seg_words) < 2:
                continue
            seg_norm = " ".join(seg_words)
            if _matches_reference_title(
                seg_words, seg_norm, title_words, title_norm, min_words=3
            ) or _matches_reference_title(
                seg_words, seg_norm, journal_words, journal_norm, min_words=2
            ):
                return True

    return False


def _is_numeric_or_tabular_line(line: _ParsedLine) -> bool:
    if line.ends_with_sentence_punct:
        return False
    numeric_count = 0
    for raw_token in line.text.split():
        cleaned = raw_token.strip("()[]{}|,;:")
        if cleaned and _NUMERIC_CELL_RE.match(cleaned) is not None:
            numeric_count += 1
    if numeric_count < _TABLE_LINE_MIN_NUMERIC_TOKENS:
        return False
    total = numeric_count + len(line.alpha_words)
    return total > 0 and (numeric_count / total) >= _TABLE_LINE_MIN_NUMERIC_RATIO


def _is_standalone_section_heading(line: _ParsedLine) -> bool:
    if line.ends_with_sentence_punct:
        return False
    if not (1 <= len(line.alpha_words) <= 10):
        return False
    return _SECTION_HEADING_LINE_RE.match(line.text) is not None


def _filter_body_lines_for_integrity(
    extracted_text: str,
    *,
    manuscript_title: str | None = None,
    journal_title: str | None = None,
) -> str:
    """Exclude running headers, footers, publisher boilerplate, title lines, and numeric tables."""
    title_words = _alpha_words(manuscript_title or "")
    journal_words = _alpha_words(journal_title or "")

    # Track non-empty lines and paragraph breaks (blank lines / excluded artifacts).
    parsed_lines: list[_ParsedLine | None] = []
    line_idx = 0
    for raw_line in extracted_text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        cleaned = " ".join(raw_line.split()).strip()
        if not cleaned:
            parsed_lines.append(None)
            continue
        candidate = _ParsedLine(
            index=line_idx,
            text=cleaned,
            alpha_words=tuple(_alpha_words(cleaned)),
            ends_with_sentence_punct=_ends_with_terminal_sentence_punctuation(cleaned),
            excluded=False,
        )
        excluded = (
            _is_boilerplate_line(candidate)
            or _matches_title_or_journal(
                candidate,
                title_words=title_words,
                journal_words=journal_words,
            )
            or _is_numeric_or_tabular_line(candidate)
        )
        parsed_lines.append(
            _ParsedLine(
                index=candidate.index,
                text=candidate.text,
                alpha_words=candidate.alpha_words,
                ends_with_sentence_punct=candidate.ends_with_sentence_punct,
                excluded=excluded,
            )
        )
        line_idx += 1

    short_line_positions: dict[str, list[int]] = {}
    for entry in parsed_lines:
        if entry is None or entry.excluded or entry.ends_with_sentence_punct:
            continue
        if not (1 <= len(entry.alpha_words) <= _RUNNING_HEADER_MAX_ALPHA_WORDS):
            continue
        if (len(set(entry.alpha_words)) / len(entry.alpha_words)) < _RUNNING_HEADER_MIN_UNIQUE_RATIO:
            continue
        norm_key = " ".join(entry.alpha_words)
        short_line_positions.setdefault(norm_key, []).append(entry.index)

    repeated_header_keys: set[str] = {
        key
        for key, positions in short_line_positions.items()
        if len(positions) >= 2
        and any(positions[i + 1] - positions[i] > 1 for i in range(len(positions) - 1))
    }

    paragraphs: list[str] = []
    current_para: list[str] = []
    for entry in parsed_lines:
        if entry is None:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
            continue
        is_repeated_header = (
            not entry.ends_with_sentence_punct
            and bool(entry.alpha_words)
            and " ".join(entry.alpha_words) in repeated_header_keys
        )
        if entry.excluded or is_repeated_header:
            if current_para:
                paragraphs.append(" ".join(current_para))
                current_para = []
            continue
        if not current_para and _is_standalone_section_heading(entry):
            paragraphs.append(entry.text)
            continue
        current_para.append(entry.text)

    if current_para:
        paragraphs.append(" ".join(current_para))

    return "\n\n".join(paragraphs)


def _evaluate_text_integrity_anomalies(
    extracted_text: str,
    *,
    manuscript_title: str | None = None,
    journal_title: str | None = None,
) -> TechnicalCheckRuleResult:
    """Detect known scholarly tortured phrases and severely repetitive / low-entropy text blocks."""
    normalized_text = " ".join(extracted_text.split())
    matched_tortured = [
        phrase
        for phrase, pattern in _TORTURED_PHRASE_PATTERNS
        if pattern.search(normalized_text) is not None
    ]

    filtered_text = _filter_body_lines_for_integrity(
        extracted_text,
        manuscript_title=manuscript_title,
        journal_title=journal_title,
    )

    # 1. Detect exact repeated sentences/blocks (>= 6 words repeated >= 4 times).
    sentence_counts: Counter[str] = Counter()
    sentence_originals: dict[str, str] = {}
    for raw_sentence in _SENTENCE_BOUNDARY_RE.split(filtered_text):
        cleaned = " ".join(raw_sentence.split()).strip()
        if not cleaned:
            continue
        words = _alpha_words(cleaned)
        if len(words) < REPETITIVE_SENTENCE_MIN_WORDS:
            continue
        norm_key = " ".join(words)
        sentence_counts[norm_key] += 1
        sentence_originals.setdefault(norm_key, cleaned)

    repeated_sentences = [
        {
            "excerpt": sentence_originals[key][:160],
            "occurrences": count,
        }
        for key, count in sentence_counts.most_common(5)
        if count >= REPETITIVE_SENTENCE_MIN_COUNT
    ]

    # 2. Detect low-entropy / low lexical diversity sliding windows over alphabetic words.
    alpha_words = _alpha_words(filtered_text)
    min_unique_ratio: float | None = None
    min_entropy: float | None = None
    low_entropy_detected = False

    if len(alpha_words) >= LOW_ENTROPY_WINDOW_WORDS:
        last_start = len(alpha_words) - LOW_ENTROPY_WINDOW_WORDS
        starts = list(range(0, last_start + 1, LOW_ENTROPY_WINDOW_STEP))
        if starts[-1] != last_start:
            starts.append(last_start)

        for start in starts:
            window = alpha_words[start : start + LOW_ENTROPY_WINDOW_WORDS]
            unique_ratio = len(set(window)) / LOW_ENTROPY_WINDOW_WORDS
            entropy = _shannon_entropy_bits(window)
            if min_unique_ratio is None or unique_ratio < min_unique_ratio:
                min_unique_ratio = unique_ratio
            if min_entropy is None or entropy < min_entropy:
                min_entropy = entropy
            if (
                unique_ratio < LOW_ENTROPY_MAX_UNIQUE_RATIO
                and entropy < LOW_ENTROPY_MAX_BITS
            ):
                low_entropy_detected = True

    repetitive_blocks_detected = bool(repeated_sentences) or low_entropy_detected
    has_anomalies = bool(matched_tortured) or repetitive_blocks_detected

    details: dict[str, Any] = {
        "tortured_phrases": matched_tortured,
        "repetitive_blocks_detected": repetitive_blocks_detected,
        "repeated_sentences": repeated_sentences,
        "min_window_unique_ratio": round(min_unique_ratio, 4) if min_unique_ratio is not None else None,
        "min_window_entropy": round(min_entropy, 4) if min_entropy is not None else None,
    }

    if has_anomalies:
        reasons: list[str] = []
        if matched_tortured:
            reasons.append(f"{len(matched_tortured)} tortured phrase(s)")
        if repetitive_blocks_detected:
            reasons.append("severely repetitive / low-entropy text block(s)")
        return TechnicalCheckRuleResult(
            rule="text_integrity_anomalies",
            passed=False,
            severity=TechnicalCheckSeverity.WARNING,
            message=(
                f"Text integrity warning for editorial review: detected {' and '.join(reasons)}."
            ),
            details=details,
        )

    return TechnicalCheckRuleResult(
        rule="text_integrity_anomalies",
        passed=True,
        severity=TechnicalCheckSeverity.INFO,
        message="No tortured phrases or severely repetitive text blocks detected.",
        details=details,
    )


def _evaluate_prior_rejected_resubmission(
    db: Session,
    *,
    manuscript: Manuscript,
    version: ManuscriptVersion,
) -> TechnicalCheckRuleResult:
    """Detect high similarity against previously rejected manuscripts in the SAME journal only."""
    rejected_rows = db.execute(
        select(Manuscript, ManuscriptVersion)
        .join(
            ManuscriptVersion,
            (ManuscriptVersion.manuscript_id == Manuscript.id)
            & (ManuscriptVersion.version_number == Manuscript.current_version_number),
        )
        .where(
            Manuscript.journal_id == manuscript.journal_id,
            Manuscript.id != manuscript.id,
            Manuscript.status == ManuscriptStatus.REJECTED.value,
            Manuscript.current_version_number > 0,
        )
        .order_by(Manuscript.id.asc())
    ).all()

    if not rejected_rows:
        return TechnicalCheckRuleResult(
            rule="prior_rejected_resubmission",
            passed=True,
            severity=TechnicalCheckSeverity.INFO,
            message="No high-similarity match against previously rejected manuscripts in this journal.",
            details={
                "threshold_percent": PRIOR_REJECTED_SIMILARITY_THRESHOLD,
                "prior_rejected_manuscript_id": None,
                "highest_similarity_score": 0.0,
                "matches": [],
            },
        )

    target_text = plagiarism_service.build_manuscript_comparison_text(manuscript, version)
    corpus: list[PlagiarismCorpusDocument] = []
    version_by_ms_id: dict[int, int] = {}
    for rejected_ms, rejected_ver in rejected_rows:
        corpus.append(
            PlagiarismCorpusDocument(
                document_id=rejected_ms.id,
                text=plagiarism_service.build_manuscript_comparison_text(
                    rejected_ms,
                    rejected_ver,
                ),
            )
        )
        version_by_ms_id[rejected_ms.id] = rejected_ver.version_number

    result = LocalPlagiarismProvider().check_similarity(
        target_document_id=manuscript.id,
        target_text=target_text,
        corpus=corpus,
    )

    highest_score = 0.0
    flagged_matches: list[dict[str, Any]] = []
    for match in result.matches:
        score = clamp_similarity_percentage(match.similarity_score)
        if score > highest_score:
            highest_score = score
        if score >= PRIOR_REJECTED_SIMILARITY_THRESHOLD:
            flagged_matches.append(
                {
                    "manuscript_id": match.document_id,
                    "version_number": version_by_ms_id.get(match.document_id),
                    "similarity_score": score,
                }
            )

    if flagged_matches:
        top = flagged_matches[0]
        return TechnicalCheckRuleResult(
            rule="prior_rejected_resubmission",
            passed=False,
            severity=TechnicalCheckSeverity.WARNING,
            message=(
                f"Potential resubmission closely matching previously rejected manuscript "
                f"#{top['manuscript_id']} ({top['similarity_score']:.1f}% similarity) in this journal."
            ),
            details={
                "threshold_percent": PRIOR_REJECTED_SIMILARITY_THRESHOLD,
                "prior_rejected_manuscript_id": top["manuscript_id"],
                "highest_similarity_score": highest_score,
                "matches": flagged_matches,
            },
        )

    return TechnicalCheckRuleResult(
        rule="prior_rejected_resubmission",
        passed=True,
        severity=TechnicalCheckSeverity.INFO,
        message="No high-similarity match against previously rejected manuscripts in this journal.",
        details={
            "threshold_percent": PRIOR_REJECTED_SIMILARITY_THRESHOLD,
            "prior_rejected_manuscript_id": None,
            "highest_similarity_score": highest_score,
            "matches": [],
        },
    )


def run_technical_check_for_manuscript(
    db: Session,
    *,
    manuscript: Manuscript,
    storage: StorageAdapter | None = None,
    commit: bool = False,
) -> TechnicalCheckReport:
    """Evaluate all technical check rules for the manuscript's latest version and persist report."""
    version = db.scalar(
        select(ManuscriptVersion).where(
            ManuscriptVersion.manuscript_id == manuscript.id,
            ManuscriptVersion.version_number == manuscript.current_version_number,
        )
    )
    if version is None:
        raise ValueError(
            f"Cannot run technical check: manuscript {manuscript.id} has no uploaded version "
            f"v{manuscript.current_version_number}."
        )

    config = journal_service.get_workflow_config(db, manuscript.journal_id)
    extracted_text = version.extracted_text or ""
    word_count = len(tokenize_raw_words(extracted_text))

    checks: list[TechnicalCheckRuleResult] = []

    # Rule 1: Latest PDF exists and meets minimum word count (>= 100 words).
    word_count_passed = word_count >= MIN_TECHNICAL_CHECK_WORD_COUNT
    checks.append(
        TechnicalCheckRuleResult(
            rule="minimum_word_count",
            passed=word_count_passed,
            message=(
                f"Extracted text contains {word_count} words (minimum {MIN_TECHNICAL_CHECK_WORD_COUNT})."
                if word_count_passed
                else (
                    f"Extracted text contains only {word_count} words; "
                    f"minimum required is {MIN_TECHNICAL_CHECK_WORD_COUNT}."
                )
            ),
            details={
                "word_count": word_count,
                "min_word_count": MIN_TECHNICAL_CHECK_WORD_COUNT,
            },
        )
    )

    # Rule 2: Scholarly Structure Check (Abstract, Body/Introduction, References/Bibliography).
    has_abstract_section = _ABSTRACT_HEADING_RE.search(extracted_text) is not None
    has_body_section = _BODY_HEADING_RE.search(extracted_text) is not None
    has_references_section = _REFERENCES_HEADING_RE.search(extracted_text) is not None
    missing_sections: list[str] = []
    if not has_abstract_section:
        missing_sections.append("Abstract")
    if not has_body_section:
        missing_sections.append("Introduction/Body")
    if not has_references_section:
        missing_sections.append("References/Bibliography")
    structure_passed = len(missing_sections) == 0
    checks.append(
        TechnicalCheckRuleResult(
            rule="scholarly_structure",
            passed=structure_passed,
            message=(
                "Recognizable Abstract, Introduction/Body, and References sections detected."
                if structure_passed
                else f"Missing recognizable scholarly section(s): {', '.join(missing_sections)}."
            ),
            details={
                "has_abstract": has_abstract_section,
                "has_introduction_or_body": has_body_section,
                "has_references": has_references_section,
                "missing_sections": missing_sections,
            },
        )
    )

    # Rule 3: Metadata completeness (non-empty title, abstract, and >= 1 keyword).
    has_title = bool(manuscript.title and manuscript.title.strip())
    has_abstract = bool(manuscript.abstract and manuscript.abstract.strip())
    non_empty_keywords = [kw.strip() for kw in (manuscript.keywords or []) if kw and kw.strip()]
    has_keywords = len(non_empty_keywords) >= 1
    metadata_passed = has_title and has_abstract and has_keywords
    missing_meta: list[str] = []
    if not has_title:
        missing_meta.append("title")
    if not has_abstract:
        missing_meta.append("abstract")
    if not has_keywords:
        missing_meta.append("keywords")
    checks.append(
        TechnicalCheckRuleResult(
            rule="metadata_completeness",
            passed=metadata_passed,
            message=(
                "Title, abstract, and keywords are complete."
                if metadata_passed
                else f"Missing required metadata field(s): {', '.join(missing_meta)}."
            ),
            details={
                "has_title": has_title,
                "has_abstract": has_abstract,
                "keyword_count": len(non_empty_keywords),
            },
        )
    )

    # Rule 4: Corresponding author designation.
    corresponding_count = sum(1 for ca in manuscript.co_authors if ca.is_corresponding)
    corresponding_passed = corresponding_count >= 1
    checks.append(
        TechnicalCheckRuleResult(
            rule="corresponding_author",
            passed=corresponding_passed,
            message=(
                f"{corresponding_count} corresponding author(s) designated."
                if corresponding_passed
                else "At least one corresponding author must be designated."
            ),
            details={"corresponding_author_count": corresponding_count},
        )
    )

    # Rule 5: Co-author ORCID ISO 7064 Mod 11-2 validation.
    supplied_orcids = [ca.orcid.strip() for ca in manuscript.co_authors if ca.orcid and ca.orcid.strip()]
    invalid_orcids = [orcid for orcid in supplied_orcids if not is_valid_orcid(orcid)]
    orcid_passed = len(invalid_orcids) == 0
    checks.append(
        TechnicalCheckRuleResult(
            rule="orcid_validity",
            passed=orcid_passed,
            message=(
                f"All {len(supplied_orcids)} supplied co-author ORCID(s) passed ISO 7064 checksum validation."
                if orcid_passed
                else f"Invalid co-author ORCID(s) detected: {', '.join(invalid_orcids)}."
            ),
            details={
                "checked_count": len(supplied_orcids),
                "invalid_orcids": invalid_orcids,
            },
        )
    )

    # Rule 6: Double-Anonymous Leak Check (when anonymity_mode == double_anonymous).
    checks.append(
        _evaluate_double_anonymous_leak_check(
            db,
            manuscript=manuscript,
            version=version,
            anonymity_mode=config.anonymity_mode,
            storage=storage,
        )
    )

    # Rule 7: Methodology & Reproducibility Presence Signals (advisory, non-blocking).
    checks.append(_evaluate_methodology_and_reproducibility(extracted_text))

    # Rule 8: Statistical Sanity Check (warning on mathematically impossible p-values).
    checks.append(_evaluate_statistical_sanity(extracted_text))

    # Rule 9: Text Integrity & Anomaly Signals (warning on tortured phrases / repetitive blocks).
    journal_obj = manuscript.journal or db.get(Journal, manuscript.journal_id)
    checks.append(
        _evaluate_text_integrity_anomalies(
            extracted_text,
            manuscript_title=manuscript.title,
            journal_title=journal_obj.title if journal_obj is not None else None,
        )
    )

    # Rule 10: Prior Rejected Resubmission Detection (same-journal only, non-blocking warning).
    checks.append(
        _evaluate_prior_rejected_resubmission(
            db,
            manuscript=manuscript,
            version=version,
        )
    )

    overall_status = (
        TechnicalCheckStatus.PASSED
        if all(
            rule.passed
            for rule in checks
            if rule.severity == TechnicalCheckSeverity.ERROR
        )
        else TechnicalCheckStatus.FAILED
    )
    report = TechnicalCheckReport(
        manuscript_id=manuscript.id,
        manuscript_version_id=version.id,
        version_number=version.version_number,
        status=overall_status.value,
        checks_json=json.dumps([rule.model_dump() for rule in checks]),
    )
    db.add(report)
    if commit:
        db.commit()
        db.refresh(report)
    else:
        db.flush()
    return report


def get_latest_technical_check_report_for_version(
    db: Session,
    *,
    manuscript_id: int,
    version_number: int,
) -> TechnicalCheckReport | None:
    """Return the most recent TechnicalCheckReport for a specific manuscript version."""
    return db.scalar(
        select(TechnicalCheckReport)
        .where(
            TechnicalCheckReport.manuscript_id == manuscript_id,
            TechnicalCheckReport.version_number == version_number,
        )
        .order_by(TechnicalCheckReport.created_at.desc(), TechnicalCheckReport.id.desc())
        .limit(1)
    )


def list_technical_check_reports_for_manuscript(
    db: Session,
    *,
    manuscript_id: int,
    current_user: User,
    version_number: int | None = None,
) -> list[TechnicalCheckReport]:
    """List technical check reports for submitting author, assigned Handling Editor, non-COI Chief Editor, or Admin."""
    manuscript = manuscript_service.get_manuscript_or_404(db, manuscript_id)
    is_authorized = (
        manuscript.submitter_id == current_user.id
        or manuscript_service.has_editorial_access(
            db,
            manuscript=manuscript,
            user=current_user,
        )
        or manuscript_service.has_pending_editor_invitation(
            db,
            manuscript=manuscript,
            user=current_user,
        )
    )
    if not is_authorized:
        raise ForbiddenError(
            "Only the submitting author, assigned Handling Editor, non-conflicted Chief Editor, or System Admin can view technical checks.",
            code="technical_checks_access_forbidden",
            details={"manuscript_id": manuscript.id},
        )

    query = select(TechnicalCheckReport).where(
        TechnicalCheckReport.manuscript_id == manuscript.id
    )
    if version_number is not None:
        query = query.where(TechnicalCheckReport.version_number == version_number)

    return list(
        db.scalars(
            query.order_by(
                TechnicalCheckReport.created_at.desc(),
                TechnicalCheckReport.id.desc(),
            )
        ).all()
    )


def serialize_technical_check_report(
    report: TechnicalCheckReport,
) -> TechnicalCheckReportResponse:
    """Deserialize persisted checks_json into a structured API response DTO."""
    raw_checks: list[dict[str, Any]] = json.loads(report.checks_json or "[]")
    return TechnicalCheckReportResponse(
        id=report.id,
        manuscript_id=report.manuscript_id,
        manuscript_version_id=report.manuscript_version_id,
        version_number=report.version_number,
        status=TechnicalCheckStatus(report.status),
        checks=[TechnicalCheckRuleResult.model_validate(item) for item in raw_checks],
        created_at=report.created_at,
    )
