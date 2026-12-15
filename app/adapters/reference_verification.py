"""Pluggable Crossref REST API reference verification adapter with offline-safe fallback."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import re
from typing import Any
from urllib.parse import quote

import httpx

_TOKEN_RE = re.compile(r"[a-z0-9]+")


@dataclass(frozen=True)
class ReferenceVerificationResult:
    """Normalized DOI and bibliographic metadata verification result."""

    doi: str
    doi_valid: bool | None = None
    verified_online: bool = False
    crossref_title: str | None = None
    crossref_year: int | None = None
    crossref_first_author: str | None = None
    crossref_journal: str | None = None
    metadata_checks: dict[str, bool | None] = field(default_factory=dict)
    metadata_mismatches: list[str] = field(default_factory=list)
    fallback_reason: str | None = None


class ReferenceVerificationClient(ABC):
    """Abstract interface for verifying bibliographic DOIs and metadata."""

    @abstractmethod
    def verify_doi(
        self,
        doi: str,
        *,
        title_hint: str | None = None,
        year_hint: int | None = None,
        first_author_hint: str | None = None,
        journal_hint: str | None = None,
    ) -> ReferenceVerificationResult:
        """Validate a DOI and compare bibliographic metadata hints against an upstream registry."""


def _tokenize(text: str) -> set[str]:
    return {tok for tok in _TOKEN_RE.findall(text.lower()) if len(tok) >= 2}


def _has_token_overlap(left: str, right: str, *, threshold: float = 0.5) -> bool:
    left_tokens = _tokenize(left)
    right_tokens = _tokenize(right)
    if not left_tokens or not right_tokens:
        return False
    overlap = len(left_tokens & right_tokens)
    return (overlap / min(len(left_tokens), len(right_tokens))) >= threshold


def _titles_match(hint: str, crossref_title: str) -> bool:
    if _has_token_overlap(hint, crossref_title):
        return True
    return hint.strip().lower() == crossref_title.strip().lower()


def _journals_match(hint: str, crossref_journal: str) -> bool:
    hint_norm = " ".join(_TOKEN_RE.findall(hint.lower()))
    ref_norm = " ".join(_TOKEN_RE.findall(crossref_journal.lower()))
    if not hint_norm or not ref_norm:
        return False
    if hint_norm in ref_norm or ref_norm in hint_norm:
        return True
    return _has_token_overlap(hint, crossref_journal)


def _extract_first_str(container: dict[str, Any], key: str) -> str | None:
    value = container.get(key)
    if isinstance(value, list) and value:
        first = value[0]
        if isinstance(first, str) and first.strip():
            return first.strip()
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _extract_crossref_year(message: dict[str, Any]) -> int | None:
    for key in ("published-print", "published-online", "issued", "created"):
        block = message.get(key)
        if not isinstance(block, dict):
            continue
        date_parts = block.get("date-parts")
        if (
            isinstance(date_parts, list)
            and date_parts
            and isinstance(date_parts[0], list)
            and date_parts[0]
            and isinstance(date_parts[0][0], int)
        ):
            return date_parts[0][0]
    return None


def _extract_crossref_first_author(message: dict[str, Any]) -> str | None:
    authors = message.get("author")
    if not isinstance(authors, list) or not authors:
        return None
    first = authors[0]
    if not isinstance(first, dict):
        return None
    family = first.get("family")
    if isinstance(family, str) and family.strip():
        return family.strip()
    name = first.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def compare_metadata_hints(
    *,
    title_hint: str | None,
    year_hint: int | None,
    first_author_hint: str | None,
    journal_hint: str | None,
    crossref_title: str | None,
    crossref_year: int | None,
    crossref_first_author: str | None,
    crossref_journal: str | None,
) -> tuple[dict[str, bool | None], list[str]]:
    """Compare locally extracted bibliography hints against Crossref metadata."""
    checks: dict[str, bool | None] = {
        "title": None,
        "year": None,
        "first_author": None,
        "journal": None,
    }
    mismatches: list[str] = []

    if title_hint and crossref_title:
        ok = _titles_match(title_hint, crossref_title)
        checks["title"] = ok
        if not ok:
            mismatches.append(
                f"Title mismatch: bibliography has '{title_hint}', Crossref reports '{crossref_title}'."
            )

    if year_hint is not None and crossref_year is not None:
        ok = year_hint == crossref_year
        checks["year"] = ok
        if not ok:
            mismatches.append(
                f"Year mismatch: bibliography has {year_hint}, Crossref reports {crossref_year}."
            )

    if first_author_hint and crossref_first_author:
        ok = first_author_hint.strip().lower() == crossref_first_author.strip().lower()
        checks["first_author"] = ok
        if not ok:
            mismatches.append(
                f"First author mismatch: bibliography has '{first_author_hint}', Crossref reports '{crossref_first_author}'."
            )

    if journal_hint and crossref_journal:
        ok = _journals_match(journal_hint, crossref_journal)
        checks["journal"] = ok
        if not ok:
            mismatches.append(
                f"Journal mismatch: bibliography has '{journal_hint}', Crossref reports '{crossref_journal}'."
            )

    return checks, mismatches


class CrossrefReferenceVerificationClient(ReferenceVerificationClient):
    """HTTP adapter for the free public Crossref REST API with strict timeout and offline fallback."""

    def __init__(
        self,
        *,
        enabled: bool = False,
        base_url: str = "https://api.crossref.org/works",
        timeout_seconds: float = 5.0,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.enabled = enabled
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._external_client = http_client

    def _build_client(self) -> httpx.Client:
        return httpx.Client(
            timeout=self.timeout_seconds,
            headers={
                "Accept": "application/json",
                "User-Agent": "ScholarlyJournalBackend/0.1.0 (mailto:noreply@journal-platform.org)",
            },
        )

    @staticmethod
    def _offline_fallback(doi: str, *, reason: str) -> ReferenceVerificationResult:
        return ReferenceVerificationResult(
            doi=doi,
            doi_valid=None,
            verified_online=False,
            fallback_reason=reason,
        )

    def verify_doi(
        self,
        doi: str,
        *,
        title_hint: str | None = None,
        year_hint: int | None = None,
        first_author_hint: str | None = None,
        journal_hint: str | None = None,
    ) -> ReferenceVerificationResult:
        """Query Crossref Works API for a DOI, falling back gracefully on timeout or error."""
        canonical_doi = doi.strip().rstrip(".,;)]}")
        if not canonical_doi:
            return ReferenceVerificationResult(
                doi=canonical_doi,
                doi_valid=False,
                verified_online=False,
                fallback_reason="empty_doi",
            )

        if not self.enabled:
            return self._offline_fallback(canonical_doi, reason="lookup_disabled")

        encoded_doi = quote(canonical_doi, safe="/")
        url = f"{self.base_url}/{encoded_doi}"

        try:
            if self._external_client is not None:
                response = self._external_client.get(
                    url,
                    headers={"Accept": "application/json"},
                    timeout=self.timeout_seconds,
                )
            else:
                with self._build_client() as client:
                    response = client.get(url)
        except httpx.TimeoutException:
            return self._offline_fallback(canonical_doi, reason="timeout")
        except httpx.HTTPError:
            return self._offline_fallback(canonical_doi, reason="network_error")

        if response.status_code == 404:
            return ReferenceVerificationResult(
                doi=canonical_doi,
                doi_valid=False,
                verified_online=True,
            )

        if response.status_code != 200:
            return self._offline_fallback(
                canonical_doi,
                reason=f"http_{response.status_code}",
            )

        try:
            payload = response.json()
        except ValueError:
            return self._offline_fallback(canonical_doi, reason="invalid_json")

        if not isinstance(payload, dict):
            return self._offline_fallback(canonical_doi, reason="invalid_json")

        message = payload.get("message")
        if not isinstance(message, dict):
            return self._offline_fallback(canonical_doi, reason="invalid_payload")

        crossref_title = _extract_first_str(message, "title")
        crossref_year = _extract_crossref_year(message)
        crossref_first_author = _extract_crossref_first_author(message)
        crossref_journal = _extract_first_str(message, "container-title")

        checks, mismatches = compare_metadata_hints(
            title_hint=title_hint,
            year_hint=year_hint,
            first_author_hint=first_author_hint,
            journal_hint=journal_hint,
            crossref_title=crossref_title,
            crossref_year=crossref_year,
            crossref_first_author=crossref_first_author,
            crossref_journal=crossref_journal,
        )

        return ReferenceVerificationResult(
            doi=canonical_doi,
            doi_valid=True,
            verified_online=True,
            crossref_title=crossref_title,
            crossref_year=crossref_year,
            crossref_first_author=crossref_first_author,
            crossref_journal=crossref_journal,
            metadata_checks=checks,
            metadata_mismatches=mismatches,
        )
