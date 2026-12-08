"""Automated pre-review technical, scholarly structure, and double-anonymous leak screening."""

import io
import json
import re
from typing import Any

from pypdf import PdfReader
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.adapters.similarity import tokenize_raw_words
from app.adapters.storage import StorageAdapter
from app.core.errors import ForbiddenError
from app.core.orcid import is_valid_orcid
from app.models.journal import AnonymityMode
from app.models.manuscript import Manuscript, ManuscriptVersion
from app.models.technical_check import TechnicalCheckReport, TechnicalCheckStatus
from app.models.user import User
from app.schemas.technical_check import (
    TechnicalCheckReportResponse,
    TechnicalCheckRuleResult,
)
from app.services import journal_service, manuscript_service

MIN_TECHNICAL_CHECK_WORD_COUNT = 100
DOUBLE_ANONYMOUS_HEADER_CHARS = 1500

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

    overall_status = (
        TechnicalCheckStatus.PASSED
        if all(rule.passed for rule in checks)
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
