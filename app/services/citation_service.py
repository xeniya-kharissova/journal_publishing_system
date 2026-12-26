"""Business logic for BibTeX, RIS, and CSL-JSON citation exports and metadata indexing."""

from datetime import UTC, date, datetime, timedelta
import json
import re
from typing import Any, NamedTuple
import unicodedata

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.core.errors import BadRequestError
from app.models.journal import Journal
from app.models.manuscript import Manuscript
from app.models.publishing import Issue
from app.schemas.citation import (
    CitationFormat,
    IndexingArticleRecord,
    IndexingArticleUrls,
    IndexingAuthorRecord,
    IndexingJournalMetadata,
)
from app.services import publishing_service

BIBTEX_MEDIA_TYPE = "application/x-bibtex"
RIS_MEDIA_TYPE = "application/x-research-info-systems"
CSL_JSON_MEDIA_TYPE = "application/vnd.citationstyles.csl+json"

_BIBTEX_SPECIAL_CHARS = str.maketrans(
    {
        "\\": r"\textbackslash{}",
        "{": r"\{",
        "}": r"\}",
        "&": r"\&",
        "%": r"\%",
        "$": r"\$",
        "#": r"\#",
        "_": r"\_",
        "~": r"\textasciitilde{}",
        "^": r"\textasciicircum{}",
    }
)


def _collapse_whitespace(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _escape_bibtex(value: str) -> str:
    return _collapse_whitespace(value).translate(_BIBTEX_SPECIAL_CHARS)


_HONORIFIC_PREFIX_RE = re.compile(
    r"^(?:(?:dr|prof|professor|mr|mrs|ms|mx|sir|rev)\.?(?:\s+|$))+",
    re.IGNORECASE,
)


def _strip_honorific_prefixes(value: str) -> str:
    return _HONORIFIC_PREFIX_RE.sub("", value).strip()


def split_author_name(full_name: str) -> tuple[str, str | None]:
    """Split a display name into (family, given) while stripping leading honorifics."""
    cleaned = _collapse_whitespace(full_name)
    if not cleaned:
        return ("Unknown", None)
    if "," in cleaned:
        family, given = cleaned.split(",", 1)
        family_clean = family.strip()
        given_clean = _strip_honorific_prefixes(given.strip()) or None
        return (family_clean or cleaned, given_clean)
    stripped = _strip_honorific_prefixes(cleaned)
    if not stripped:
        return (cleaned, None)
    parts = stripped.split(" ")
    if len(parts) == 1:
        return (parts[0], None)
    return (parts[-1], " ".join(parts[:-1]))


def _publication_year(manuscript: Manuscript) -> int | None:
    if manuscript.published_at is not None:
        return manuscript.published_at.year
    if manuscript.issue is not None and manuscript.issue.volume is not None:
        return manuscript.issue.volume.year
    return None


def _build_bibtex_cite_key(manuscript: Manuscript) -> str:
    first_family = "article"
    if manuscript.co_authors:
        family, _ = split_author_name(manuscript.co_authors[0].full_name)
        ascii_family = (
            unicodedata.normalize("NFKD", family)
            .encode("ascii", "ignore")
            .decode("ascii")
            .lower()
        )
        sanitized = re.sub(r"[^a-z0-9]+", "", ascii_family)
        if sanitized:
            first_family = sanitized
    year = _publication_year(manuscript)
    year_part = str(year) if year is not None else "nd"
    return f"{first_family}{year_part}_{manuscript.id}"


def format_bibtex(manuscript: Manuscript) -> str:
    """Serialize a published manuscript into a syntactically valid BibTeX @article record."""
    cite_key = _build_bibtex_cite_key(manuscript)
    issue = manuscript.issue
    volume = issue.volume if issue is not None else None
    year = _publication_year(manuscript)

    author_entries: list[str] = []
    for author in manuscript.co_authors:
        family, given = split_author_name(author.full_name)
        if given:
            author_entries.append(f"{_escape_bibtex(family)}, {_escape_bibtex(given)}")
        else:
            author_entries.append(_escape_bibtex(family))

    fields: list[tuple[str, str]] = [
        ("title", _escape_bibtex(manuscript.title)),
    ]
    if author_entries:
        fields.append(("author", " and ".join(author_entries)))
    fields.append(("journal", _escape_bibtex(manuscript.journal.title)))
    if year is not None:
        fields.append(("year", str(year)))
    if volume is not None:
        fields.append(("volume", str(volume.number)))
    if issue is not None:
        fields.append(("number", str(issue.number)))
    if manuscript.page_range:
        fields.append(("pages", _escape_bibtex(manuscript.page_range)))
    if manuscript.journal.issn:
        fields.append(("issn", _collapse_whitespace(manuscript.journal.issn)))
    if manuscript.doi:
        fields.append(("doi", _collapse_whitespace(manuscript.doi)))
    if manuscript.journal.publisher_name:
        fields.append(("publisher", _escape_bibtex(manuscript.journal.publisher_name)))
    if manuscript.keywords:
        cleaned_keywords = [_escape_bibtex(kw) for kw in manuscript.keywords if kw and kw.strip()]
        if cleaned_keywords:
            fields.append(("keywords", ", ".join(cleaned_keywords)))

    lines = [f"@article{{{cite_key},"]
    for idx, (key, val) in enumerate(fields):
        trailing = "," if idx < len(fields) - 1 else ""
        lines.append(f"  {key} = {{{val}}}{trailing}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def _split_page_range(page_range: str | None) -> tuple[str | None, str | None]:
    if not page_range:
        return (None, None)
    cleaned = _collapse_whitespace(page_range)
    if not cleaned:
        return (None, None)
    parts = re.split(r"\s*[-–—]+\s*", cleaned, maxsplit=1)
    if len(parts) == 2 and parts[0] and parts[1]:
        return (parts[0], parts[1])
    return (cleaned, None)


def format_ris(manuscript: Manuscript) -> str:
    """Serialize a published manuscript into a syntactically valid RIS record."""
    issue = manuscript.issue
    volume = issue.volume if issue is not None else None
    year = _publication_year(manuscript)

    lines: list[str] = [
        "TY  - JOUR",
        f"TI  - {_collapse_whitespace(manuscript.title)}",
    ]
    for author in manuscript.co_authors:
        family, given = split_author_name(author.full_name)
        formatted = f"{family}, {given}" if given else family
        lines.append(f"AU  - {formatted}")

    lines.append(f"JO  - {_collapse_whitespace(manuscript.journal.title)}")
    if year is not None:
        lines.append(f"PY  - {year}")
    if manuscript.published_at is not None:
        lines.append(f"DA  - {manuscript.published_at.strftime('%Y/%m/%d')}/")
    if volume is not None:
        lines.append(f"VL  - {volume.number}")
    if issue is not None:
        lines.append(f"IS  - {issue.number}")
    start_page, end_page = _split_page_range(manuscript.page_range)
    if start_page:
        lines.append(f"SP  - {start_page}")
    if end_page:
        lines.append(f"EP  - {end_page}")
    if manuscript.journal.issn:
        lines.append(f"SN  - {_collapse_whitespace(manuscript.journal.issn)}")
    if manuscript.doi:
        lines.append(f"DO  - {_collapse_whitespace(manuscript.doi)}")
    if manuscript.journal.publisher_name:
        lines.append(f"PB  - {_collapse_whitespace(manuscript.journal.publisher_name)}")
    if manuscript.abstract:
        abstract_clean = _collapse_whitespace(manuscript.abstract)
        if abstract_clean:
            lines.append(f"AB  - {abstract_clean}")
    for kw in manuscript.keywords or []:
        kw_clean = _collapse_whitespace(kw)
        if kw_clean:
            lines.append(f"KW  - {kw_clean}")
    lines.append("ER  - ")
    return "\n".join(lines) + "\n"


def build_csl_json_payload(manuscript: Manuscript) -> dict[str, Any]:
    """Build a standards-compliant CSL-JSON 1.0 object for a published article."""
    issue = manuscript.issue
    volume = issue.volume if issue is not None else None
    year = _publication_year(manuscript)

    authors: list[dict[str, str]] = []
    for author in manuscript.co_authors:
        family, given = split_author_name(author.full_name)
        if given:
            authors.append({"family": family, "given": given})
        else:
            authors.append({"literal": family})

    record: dict[str, Any] = {
        "id": manuscript.doi or f"article-{manuscript.id}",
        "type": "article-journal",
        "title": _collapse_whitespace(manuscript.title),
        "author": authors,
        "container-title": _collapse_whitespace(manuscript.journal.title),
    }
    if manuscript.journal.issn:
        record["ISSN"] = _collapse_whitespace(manuscript.journal.issn)
    if volume is not None:
        record["volume"] = str(volume.number)
    if issue is not None:
        record["issue"] = str(issue.number)
    if manuscript.page_range:
        record["page"] = _collapse_whitespace(manuscript.page_range)
    if manuscript.published_at is not None:
        record["issued"] = {
            "date-parts": [
                [
                    manuscript.published_at.year,
                    manuscript.published_at.month,
                    manuscript.published_at.day,
                ]
            ]
        }
    elif year is not None:
        record["issued"] = {"date-parts": [[year]]}
    if manuscript.doi:
        doi_clean = _collapse_whitespace(manuscript.doi)
        record["DOI"] = doi_clean
        record["URL"] = f"https://doi.org/{doi_clean}"
    if manuscript.journal.publisher_name:
        record["publisher"] = _collapse_whitespace(manuscript.journal.publisher_name)
    if manuscript.abstract:
        abstract_clean = _collapse_whitespace(manuscript.abstract)
        if abstract_clean:
            record["abstract"] = abstract_clean
    return record


def format_csl_json(manuscript: Manuscript) -> str:
    """Serialize a published manuscript into formatted CSL-JSON text."""
    return json.dumps(build_csl_json_payload(manuscript), ensure_ascii=False, indent=2) + "\n"


def export_article_citation(
    db: Session,
    *,
    manuscript_id: int,
    fmt: CitationFormat,
) -> tuple[str, str, str]:
    """Return (serialized_payload, media_type, download_filename) for a published article."""
    manuscript = publishing_service.get_published_manuscript_or_404(
        db,
        manuscript_id=manuscript_id,
    )
    if fmt == CitationFormat.BIBTEX:
        return (
            format_bibtex(manuscript),
            BIBTEX_MEDIA_TYPE,
            f"article-{manuscript.id}.bib",
        )
    if fmt == CitationFormat.RIS:
        return (
            format_ris(manuscript),
            RIS_MEDIA_TYPE,
            f"article-{manuscript.id}.ris",
        )
    return (
        format_csl_json(manuscript),
        CSL_JSON_MEDIA_TYPE,
        f"article-{manuscript.id}.csl.json",
    )


_DATE_ONLY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class _DateBound(NamedTuple):
    dt: datetime
    inclusive: bool


def _parse_date_bound(
    raw: str,
    *,
    param_name: str,
    is_upper: bool,
) -> _DateBound:
    """Parse an ISO 8601 date (YYYY-MM-DD) or datetime string into a UTC _DateBound."""
    cleaned = raw.strip()
    if not cleaned:
        raise BadRequestError(
            f"Query parameter '{param_name}' cannot be empty.",
            code="invalid_date_format",
            details={"parameter": param_name, "value": raw},
        )
    try:
        if _DATE_ONLY_RE.match(cleaned):
            parsed_date = date.fromisoformat(cleaned)
            start_of_day = datetime(
                parsed_date.year,
                parsed_date.month,
                parsed_date.day,
                tzinfo=UTC,
            )
            if is_upper:
                return _DateBound(start_of_day + timedelta(days=1), False)
            return _DateBound(start_of_day, True)

        iso_candidate = cleaned[:-1] + "+00:00" if cleaned.endswith(("Z", "z")) else cleaned
        parsed_dt = datetime.fromisoformat(iso_candidate)
        if parsed_dt.tzinfo is None:
            parsed_dt = parsed_dt.replace(tzinfo=UTC)
        else:
            parsed_dt = parsed_dt.astimezone(UTC)
        return _DateBound(parsed_dt, True)
    except ValueError as exc:
        raise BadRequestError(
            f"Invalid ISO 8601 date or datetime for '{param_name}': '{raw}'.",
            code="invalid_date_format",
            details={"parameter": param_name, "value": raw},
        ) from exc


def _serialize_indexing_record(manuscript: Manuscript) -> IndexingArticleRecord:
    issue = manuscript.issue
    volume = issue.volume if issue is not None else None
    authors: list[IndexingAuthorRecord] = []
    for author in manuscript.co_authors:
        family, given = split_author_name(author.full_name)
        authors.append(
            IndexingAuthorRecord(
                author_order=author.author_order,
                full_name=author.full_name,
                given=given,
                family=family,
                affiliation=author.affiliation,
                orcid=author.orcid,
                is_corresponding=author.is_corresponding,
            )
        )

    article_id = manuscript.id
    journal = manuscript.journal
    return IndexingArticleRecord(
        oai_identifier=f"oai:scholarly-journal:{journal.slug}:article/{article_id}",
        datestamp=manuscript.published_at,
        set_spec=journal.slug,
        article_id=article_id,
        type="journal-article",
        doi=manuscript.doi,
        title=manuscript.title,
        abstract=manuscript.abstract,
        keywords=list(manuscript.keywords or []),
        subject_area=manuscript.subject_area,
        authors=authors,
        journal=IndexingJournalMetadata(
            id=journal.id,
            slug=journal.slug,
            title=journal.title,
            issn=journal.issn,
            publisher_name=journal.publisher_name,
            doi_prefix=journal.doi_prefix,
        ),
        volume=volume.number if volume is not None else None,
        issue=issue.number if issue is not None else None,
        page_range=manuscript.page_range,
        publication_year=_publication_year(manuscript),
        published_at=manuscript.published_at,
        urls=IndexingArticleUrls(
            detail=f"/api/v1/public/articles/{article_id}",
            html=f"/api/v1/public/articles/{article_id}/html",
            pdf=f"/api/v1/public/articles/{article_id}/pdf",
            bibtex=f"/api/v1/public/articles/{article_id}/citation/bibtex",
            ris=f"/api/v1/public/articles/{article_id}/citation/ris",
            csl_json=f"/api/v1/public/articles/{article_id}/citation/csl-json",
        ),
    )


def list_indexing_articles_paginated(
    db: Session,
    *,
    journal_slug: str | None = None,
    from_date: str | None = None,
    until_date: str | None = None,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[IndexingArticleRecord], int]:
    """Return paginated OAI-PMH / Crossref-style metadata records for published articles only."""
    from_bound: _DateBound | None = None
    until_bound: _DateBound | None = None

    if from_date is not None:
        from_bound = _parse_date_bound(from_date, param_name="from_date", is_upper=False)
    if until_date is not None:
        until_bound = _parse_date_bound(until_date, param_name="until_date", is_upper=True)

    if from_bound is not None and until_bound is not None:
        if (until_bound.inclusive and from_bound.dt > until_bound.dt) or (
            not until_bound.inclusive and from_bound.dt >= until_bound.dt
        ):
            raise BadRequestError(
                "'from_date' must be earlier than or equal to 'until_date'.",
                code="invalid_date_range",
                details={"from_date": from_date, "until_date": until_date},
            )

    query = publishing_service.build_public_published_articles_query()

    if journal_slug is not None and journal_slug.strip():
        query = query.where(Journal.slug == journal_slug.strip().lower())

    if from_bound is not None:
        query = query.where(
            Manuscript.published_at.is_not(None),
            Manuscript.published_at >= from_bound.dt,
        )

    if until_bound is not None:
        query = query.where(Manuscript.published_at.is_not(None))
        if until_bound.inclusive:
            query = query.where(Manuscript.published_at <= until_bound.dt)
        else:
            query = query.where(Manuscript.published_at < until_bound.dt)

    total = db.scalar(select(func.count()).select_from(query.subquery())) or 0
    rows = list(
        db.scalars(
            query.options(
                selectinload(Manuscript.journal),
                selectinload(Manuscript.co_authors),
                selectinload(Manuscript.issue).selectinload(Issue.volume),
            )
            .order_by(Manuscript.published_at.desc(), Manuscript.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
    )
    return [_serialize_indexing_record(m) for m in rows], int(total)
