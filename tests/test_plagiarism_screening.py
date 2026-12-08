"""HTTP API tests for local plagiarism screening, multi-tenant privacy, RBAC/COI, and acceptance gate."""

from collections.abc import Callable, Sequence
import io
import textwrap
from typing import Any

from fastapi.testclient import TestClient
from pypdf import PdfWriter
from sqlalchemy.orm import Session

from app.adapters.plagiarism import (
    PlagiarismCheckResult,
    PlagiarismCorpusDocument,
    PlagiarismProvider,
    PlagiarismSourceMatch,
)
from app.api.deps import get_plagiarism_provider
from app.models.manuscript import Manuscript, ManuscriptStatus


def _blank_pdf() -> bytes:
    """Create a valid PDF with no extractable text (triggers metadata fallback)."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _pdf_with_text(text: str) -> bytes:
    """Create a minimal valid single-page PDF containing extractable plain text for pypdf."""
    escaped = (
        text.replace("\\", "\\\\")
        .replace("(", "\\(")
        .replace(")", "\\)")
        .replace("\r", " ")
        .replace("\n", " ")
    )
    # Wrap lines on word boundaries (~90 chars) so pypdf extracts intact words cleanly.
    chunks = (
        textwrap.wrap(
            escaped,
            width=90,
            break_long_words=True,
            break_on_hyphens=False,
        )
        or [""]
    )
    lines = ["BT", "/F1 11 Tf", "50 750 Td", "14 TL"]
    for idx, chunk in enumerate(chunks):
        if idx == 0:
            lines.append(f"({chunk}) Tj")
        else:
            lines.append(f"T* ({chunk}) Tj")
    lines.append("ET")
    stream_bytes = "\n".join(lines).encode("latin-1", errors="replace")

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        (
            b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n"
        ),
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
        (
            f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        ),
    ]

    output = io.BytesIO()
    output.write(b"%PDF-1.4\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(output.tell())
        output.write(obj)

    xref_pos = output.tell()
    output.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.write(b"0000000000 65535 f \n")
    for offset in offsets:
        output.write(f"{offset:010d} 00000 n \n".encode("ascii"))

    output.write(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return output.getvalue()


def _create_journal(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    title: str,
    slug: str,
    min_reviewers: int = 1,
    require_plagiarism_check: bool = False,
    require_desk_review: bool = False,
) -> dict[str, Any]:
    resp = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={"title": title, "slug": slug},
    )
    assert resp.status_code == 201, resp.text
    journal = resp.json()
    cfg = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "min_reviewers": min_reviewers,
            "require_plagiarism_check": require_plagiarism_check,
            "require_desk_review": require_desk_review,
            "auto_assign_editor": False,
            "auto_invite_reviewers": False,
            "auto_run_plagiarism_on_submit": False,
        },
    )
    assert cfg.status_code == 200, cfg.text
    return journal


def _assign_role(
    client: TestClient,
    admin_headers: dict[str, str],
    *,
    journal_id: int,
    user_id: int,
    role: str,
) -> None:
    resp = client.post(
        f"/api/v1/journals/{journal_id}/members",
        headers=admin_headers,
        json={"user_id": user_id, "role": role},
    )
    assert resp.status_code == 201, resp.text


def _create_and_upload_manuscript(
    client: TestClient,
    *,
    journal_id: int,
    author_headers: dict[str, str],
    title: str,
    abstract: str,
    keywords: list[str],
    pdf_bytes: bytes,
    co_authors: list[dict[str, Any]] | None = None,
    submit: bool = True,
) -> dict[str, Any]:
    draft = client.post(
        "/api/v1/manuscripts",
        headers=author_headers,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": abstract,
            "keywords": keywords,
            "co_authors": co_authors or [],
        },
    )
    assert draft.status_code == 201, draft.text
    ms = draft.json()

    upload = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions",
        headers=author_headers,
        files={"file": ("paper_v1.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload.status_code == 201, upload.text

    if submit:
        submitted = client.post(
            f"/api/v1/manuscripts/{ms['id']}/submit",
            headers=author_headers,
        )
        assert submitted.status_code == 200, submitted.text
        return submitted.json()

    return client.get(f"/api/v1/manuscripts/{ms['id']}", headers=author_headers).json()


def _complete_single_review(
    client: TestClient,
    *,
    manuscript_id: int,
    editor_headers: dict[str, str],
    reviewer_id: int,
    reviewer_headers: dict[str, str],
) -> None:
    inv = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/invitations",
        headers=editor_headers,
        json={"reviewer_id": reviewer_id},
    )
    assert inv.status_code == 201, inv.text
    inv_id = inv.json()["id"]
    assert (
        client.post(
            f"/api/v1/review-invitations/{inv_id}/accept",
            headers=reviewer_headers,
        ).status_code
        == 200
    )
    rev = client.post(
        f"/api/v1/review-invitations/{inv_id}/review",
        headers=reviewer_headers,
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 4,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Solid manuscript ready for acceptance.",
        },
    )
    assert rev.status_code == 201, rev.text


_CORPUS_SOURCE_PROSE = (
    "Distributed Byzantine consensus protocols under asymmetric network partitions require "
    "deterministic quorum intersection and authenticated leader rotation to preserve safety. "
    "Our experimental harness benchmarks throughput, tail latency, and message amplification "
    "across geo-replicated validator clusters experiencing packet drops and clock skew. "
    "Adaptive batching combined with speculative pipeline commits reduces confirmation delay "
    "by forty two percent without weakening cryptographic finality guarantees."
)

_HIGH_OVERLAP_PROSE = (
    "Distributed Byzantine consensus protocols under asymmetric network partitions require "
    "deterministic quorum intersection and authenticated leader rotation to preserve safety. "
    "Our experimental harness benchmarks throughput, tail latency, and message amplification "
    "across geo-replicated validator clusters experiencing packet drops and clock skew. "
    "We additionally evaluate recovery intervals after regional datacenter outages."
)

_MODERATE_OVERLAP_PROSE = (
    "Distributed Byzantine consensus protocols under asymmetric network partitions require "
    "deterministic quorum intersection and authenticated leader rotation to preserve safety. "
    "In contrast, our agricultural sensor firmware schedules solar micro-inverters, soil moisture "
    "telemetry, greenhouse irrigation valves, chlorophyll fluorescence imaging, orchard frost alarms, "
    "meteorological barometers, and autonomous tractor navigation routes across rural vineyards "
    "while optimizing battery longevity during winter dormancy periods."
)

_UNRELATED_PROSE = (
    "Medieval botanical manuscripts from Iberian monasteries catalogued medicinal herbs, "
    "saffron cultivation schedules, olive pressing yields, and monastic apothecary tinctures. "
    "Paleographic pigment spectroscopy reveals cinnabar, lapis lazuli, and iron gall ink "
    "formulations preserved across illuminated parchment folios from the thirteenth century."
)

_DISTINCT_CLEAN_PROSE = (
    "Abyssal hydrothermal vents along mid-ocean volcanic ridges emit mineral-rich plumes "
    "hosting chemosynthetic tubeworms, vent shrimp, and thermophilic archaea communities. "
    "Autonomous bathymetric submersibles record sonar backscatter, dissolved sulfide gradients, "
    "and basaltic chimney mineralization rates at depths exceeding three thousand meters."
)


def test_plagiarism_classification_thresholds_published_and_same_journal_sources(
    client: TestClient,
    admin_headers: dict[str, str],
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(client, admin_headers, title="Systems Journal", slug="systems-j")
    journal_b = _create_journal(client, admin_headers, title="Archive Journal", slug="archive-j")

    chief_a = register_user(email="chief.a@uni.edu", full_name="Prof. Alice Chief")
    editor_a = register_user(email="editor.a@uni.edu", full_name="Dr. Bob Editor")
    author_src = register_user(
        email="secret.source.author@uni.edu",
        full_name="Dr. Secret Source Author",
    )
    author_tgt = register_user(email="target.author@uni.edu", full_name="Dr. Target Author")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=editor_a["id"], role="handling_editor")

    chief_a_headers = auth_headers_for(email=chief_a["email"])
    editor_a_headers = auth_headers_for(email=editor_a["email"])
    author_src_headers = auth_headers_for(email=author_src["email"])
    author_tgt_headers = auth_headers_for(email=author_tgt["email"])

    # 1. Existing submitted manuscript in the SAME journal
    same_journal_source = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_src_headers,
        title="Original BFT Quorum Paper",
        abstract="Original abstract about consensus.",
        keywords=["bft", "consensus"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
        co_authors=[
            {
                "full_name": "Dr. Secret Source Author",
                "email": "secret.source.author@uni.edu",
                "orcid": "0000-0002-1825-0097",
                "is_corresponding": True,
            }
        ],
    )

    # 2. Published manuscript in ANOTHER journal (published_repository scope)
    published_other = _create_and_upload_manuscript(
        client,
        journal_id=journal_b["id"],
        author_headers=author_src_headers,
        title="Published Archival BFT Benchmark",
        abstract="Published consensus benchmark study.",
        keywords=["consensus", "benchmark"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
    )
    pub_row = db_session.get(Manuscript, published_other["id"])
    assert pub_row is not None
    pub_row.status = ManuscriptStatus.PUBLISHED.value
    db_session.commit()

    # 3. High-similarity target manuscript in Journal A
    ms_high = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_tgt_headers,
        title="High Overlap Consensus Submission",
        abstract="Consensus paper with heavy text reuse.",
        keywords=["consensus"],
        pdf_bytes=_pdf_with_text(_HIGH_OVERLAP_PROSE),
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_high['id']}/assign-editor",
            headers=chief_a_headers,
            json={"editor_id": editor_a["id"]},
        ).status_code
        == 200
    )

    high_resp = client.post(
        f"/api/v1/manuscripts/{ms_high['id']}/versions/1/plagiarism-checks",
        headers=editor_a_headers,
    )
    assert high_resp.status_code == 201, high_resp.text
    high_data = high_resp.json()
    assert high_data["manuscript_id"] == ms_high["id"]
    assert high_data["version_number"] == 1
    assert high_data["status"] == "high_similarity"
    assert high_data["similarity_score"] >= 30.0
    assert high_data["potential_double_submission"] is False
    assert high_data["checked_by_id"] == editor_a["id"]

    # Both same_journal and published_repository matches expose full non-PII metadata + excerpts
    sources_by_scope = {s["source_scope"]: s for s in high_data["matched_sources"]}
    assert "same_journal" in sources_by_scope
    assert "published_repository" in sources_by_scope

    same_match = sources_by_scope["same_journal"]
    assert same_match["matched_manuscript_id"] == same_journal_source["id"]
    assert same_match["matched_version_number"] == 1
    assert same_match["journal_id"] == journal_a["id"]
    assert same_match["title"] == "Original BFT Quorum Paper"
    assert same_match["similarity_score"] >= 30.0
    assert len(same_match["matched_excerpts"]) >= 1

    pub_match = sources_by_scope["published_repository"]
    assert pub_match["matched_manuscript_id"] == published_other["id"]
    assert pub_match["matched_version_number"] == 1
    assert pub_match["journal_id"] == journal_b["id"]
    assert pub_match["title"] == "Published Archival BFT Benchmark"
    assert len(pub_match["matched_excerpts"]) >= 1

    # Strict zero author PII leakage
    assert "Secret Source Author" not in high_resp.text
    assert "secret.source.author@uni.edu" not in high_resp.text
    assert "0000-0002-1825-0097" not in high_resp.text

    # 4. Flagged (intermediate 15.0 <= score < 30.0) target manuscript
    ms_flagged = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_tgt_headers,
        title="Hybrid Consensus and Vineyard Telemetry",
        abstract="Partial overlap paper.",
        keywords=["telemetry"],
        pdf_bytes=_pdf_with_text(_MODERATE_OVERLAP_PROSE),
    )
    flagged_resp = client.post(
        f"/api/v1/manuscripts/{ms_flagged['id']}/versions/1/plagiarism-checks",
        headers=chief_a_headers,
    )
    assert flagged_resp.status_code == 201, flagged_resp.text
    flagged_data = flagged_resp.json()
    assert flagged_data["status"] == "flagged", flagged_data
    assert 15.0 <= flagged_data["similarity_score"] < 30.0
    assert flagged_data["potential_double_submission"] is False

    # 5. Clean (< 15.0) target manuscript on unrelated topic
    ms_clean = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_tgt_headers,
        title="Iberian Monastic Botanical Folios",
        abstract="Historical botany and ink spectroscopy.",
        keywords=["botany", "paleography"],
        pdf_bytes=_pdf_with_text(_UNRELATED_PROSE),
    )
    clean_resp = client.post(
        f"/api/v1/manuscripts/{ms_clean['id']}/versions/1/plagiarism-checks",
        headers=chief_a_headers,
    )
    assert clean_resp.status_code == 201, clean_resp.text
    clean_data = clean_resp.json()
    assert clean_data["status"] == "clean"
    assert clean_data["similarity_score"] < 15.0
    assert clean_data["potential_double_submission"] is False


def test_sparse_pdf_metadata_fallback_self_exclusion_draft_exclusion_and_history(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(client, admin_headers, title="Fallback Journal", slug="fallback-j")
    chief = register_user(email="chief.fb@uni.edu")
    author_1 = register_user(email="author1.fb@uni.edu")
    author_2 = register_user(email="author2.fb@uni.edu")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    chief_headers = auth_headers_for(email=chief["email"])
    author_1_headers = auth_headers_for(email=author_1["email"])
    author_2_headers = auth_headers_for(email=author_2["email"])

    shared_title = "Quantum Error Mitigation on Superconducting Transmon Lattices"
    shared_abstract = (
        "We formulate a zero-noise extrapolation framework for superconducting transmon "
        "processors using randomized Pauli twirling, pulse-level calibration, and fidelity "
        "tomography across twenty seven physical qubits."
    )
    shared_keywords = ["quantum computing", "error mitigation", "transmon"]

    # Manuscript 1 uploaded with a valid sparse-text PDF (5-14 words -> passes preflight, triggers metadata fallback)
    sparse_v1_pdf = _pdf_with_text("Cover sheet draft version one for submission.")
    sparse_v2_pdf = _pdf_with_text("Cover sheet revised version two for submission.")
    ms_1 = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_1_headers,
        title=shared_title,
        abstract=shared_abstract,
        keywords=shared_keywords,
        pdf_bytes=sparse_v1_pdf,
        submit=True,
    )

    # Manuscript 2 is an identical DRAFT (must be excluded from comparison corpus!)
    ms_draft = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_2_headers,
        title=shared_title,
        abstract=shared_abstract,
        keywords=shared_keywords,
        pdf_bytes=_pdf_with_text("Preliminary cover page draft manuscript text."),  # sparse (< 15 words) -> metadata fallback
        submit=False,
    )

    # Move ms_1 -> under_review -> minor_revision -> upload v2 -> resubmit to test self-version exclusion
    assert client.post(f"/api/v1/manuscripts/{ms_1['id']}/advance-to-review", headers=chief_headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_1['id']}/decisions",
            headers=chief_headers,
            json={"decision": "minor_revision", "decision_letter": "Please upload v2."},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_1['id']}/versions",
            headers=author_1_headers,
            files={"file": ("paper_v2.pdf", sparse_v2_pdf, "application/pdf")},
            data={"response_to_reviewers": "Minor clarifications added."},
        ).status_code
        == 201
    )
    assert client.post(f"/api/v1/manuscripts/{ms_1['id']}/resubmit", headers=author_1_headers).status_code == 200

    # Check v2: must strictly exclude ms_1's own v1/v2 AND exclude ms_draft -> 0.0% clean
    rep_v2_first = client.post(
        f"/api/v1/manuscripts/{ms_1['id']}/versions/2/plagiarism-checks",
        headers=chief_headers,
    )
    assert rep_v2_first.status_code == 201, rep_v2_first.text
    first_data = rep_v2_first.json()
    assert first_data["similarity_score"] == 0.0
    assert first_data["status"] == "clean"
    assert first_data["matched_sources"] == []

    # Also check v1 explicitly
    rep_v1 = client.post(
        f"/api/v1/manuscripts/{ms_1['id']}/versions/1/plagiarism-checks",
        headers=chief_headers,
    )
    assert rep_v1.status_code == 201
    assert rep_v1.json()["similarity_score"] == 0.0

    # Now submit ms_draft so it enters the corpus -> fallback metadata comparison detects high_similarity!
    assert client.post(f"/api/v1/manuscripts/{ms_draft['id']}/submit", headers=author_2_headers).status_code == 200

    rep_v2_second = client.post(
        f"/api/v1/manuscripts/{ms_1['id']}/versions/2/plagiarism-checks",
        headers=chief_headers,
    )
    assert rep_v2_second.status_code == 201, rep_v2_second.text
    second_data = rep_v2_second.json()
    assert second_data["status"] == "high_similarity"
    assert second_data["similarity_score"] >= 90.0
    assert second_data["matched_sources"][0]["matched_manuscript_id"] == ms_draft["id"]

    # Re-runs preserve full history newest-first, with optional ?version_number filter
    all_reports = client.get(
        f"/api/v1/manuscripts/{ms_1['id']}/plagiarism-reports",
        headers=chief_headers,
    )
    assert all_reports.status_code == 200
    all_ids = [r["id"] for r in all_reports.json()]
    assert all_ids == [second_data["id"], rep_v1.json()["id"], first_data["id"]]

    v2_reports = client.get(
        f"/api/v1/manuscripts/{ms_1['id']}/plagiarism-reports",
        params={"version_number": 2},
        headers=chief_headers,
    )
    assert v2_reports.status_code == 200
    assert [r["id"] for r in v2_reports.json()] == [second_data["id"], first_data["id"]]

    # Detail endpoint matches created payload; unknown report/version return 404
    detail = client.get(f"/api/v1/plagiarism-reports/{second_data['id']}", headers=chief_headers)
    assert detail.status_code == 200
    assert detail.json()["id"] == second_data["id"]
    assert detail.json()["matched_sources"] == second_data["matched_sources"]

    assert (
        client.get("/api/v1/plagiarism-reports/999999", headers=chief_headers).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_1['id']}/versions/99/plagiarism-checks",
            headers=chief_headers,
        ).status_code
        == 404
    )


def test_cross_journal_unpublished_masking_and_double_submission_detection(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(client, admin_headers, title="Journal Alpha", slug="journal-alpha")
    journal_b = _create_journal(client, admin_headers, title="Journal Beta", slug="journal-beta")

    chief_a = register_user(email="chief.alpha@uni.edu")
    author = register_user(email="double.submitter@uni.edu", full_name="Dr. Double Submitter")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    chief_a_headers = auth_headers_for(email=chief_a["email"])
    author_headers = auth_headers_for(email=author["email"])

    secret_b_title = "SECRET_CONFIDENTIAL_BETA_TITLE_XYZ"
    ms_b_unpublished = _create_and_upload_manuscript(
        client,
        journal_id=journal_b["id"],
        author_headers=author_headers,
        title=secret_b_title,
        abstract="Confidential unpublished submission to Journal Beta.",
        keywords=["consensus", "byzantine"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
        submit=True,
    )

    # Case 1: High overlap (>= 30.0%) against unpublished manuscript in Journal B -> masked + double submission flag
    ms_a_double = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_headers,
        title="Simultaneous Submission to Journal Alpha",
        abstract="Submitted simultaneously to two venues.",
        keywords=["consensus"],
        pdf_bytes=_pdf_with_text(_HIGH_OVERLAP_PROSE),
        submit=True,
    )

    resp_high = client.post(
        f"/api/v1/manuscripts/{ms_a_double['id']}/versions/1/plagiarism-checks",
        headers=chief_a_headers,
    )
    assert resp_high.status_code == 201, resp_high.text
    data_high = resp_high.json()
    assert data_high["status"] == "high_similarity"
    assert data_high["similarity_score"] >= 30.0
    assert data_high["potential_double_submission"] is True
    assert len(data_high["matched_sources"]) == 1

    masked_source = data_high["matched_sources"][0]
    assert masked_source["source_scope"] == "cross_journal_unpublished"
    assert masked_source["matched_manuscript_id"] is None
    assert masked_source["matched_version_number"] is None
    assert masked_source["journal_id"] is None
    assert masked_source["title"] == "Confidential manuscript in another journal"
    assert masked_source["matched_excerpts"] == []
    assert masked_source["similarity_score"] >= 30.0

    # Ensure zero cross-tenant metadata leakage anywhere in the serialized response
    assert secret_b_title not in resp_high.text
    assert "Double Submitter" not in resp_high.text
    assert "double.submitter@uni.edu" not in resp_high.text
    assert f'"matched_manuscript_id":{ms_b_unpublished["id"]}' not in resp_high.text.replace(" ", "")

    # Case 2: Moderate overlap (15.0 <= score < 30.0) against Journal B -> masked, potential_double_submission=False
    ms_a_moderate = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_headers,
        title="Partially Overlapping Cross-Journal Paper",
        abstract="Moderate overlap only.",
        keywords=["telemetry"],
        pdf_bytes=_pdf_with_text(_MODERATE_OVERLAP_PROSE),
        submit=True,
    )
    resp_mod = client.post(
        f"/api/v1/manuscripts/{ms_a_moderate['id']}/versions/1/plagiarism-checks",
        headers=chief_a_headers,
    )
    assert resp_mod.status_code == 201, resp_mod.text
    data_mod = resp_mod.json()
    assert data_mod["potential_double_submission"] is False
    cross_sources = [
        s for s in data_mod["matched_sources"] if s["source_scope"] == "cross_journal_unpublished"
    ]
    assert len(cross_sources) == 1
    assert cross_sources[0]["matched_manuscript_id"] is None
    assert cross_sources[0]["journal_id"] is None
    assert cross_sources[0]["title"] == "Confidential manuscript in another journal"
    assert cross_sources[0]["matched_excerpts"] == []
    assert cross_sources[0]["similarity_score"] < 30.0


def test_plagiarism_endpoints_rbac_and_self_coi_recusal(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal_a = _create_journal(client, admin_headers, title="RBAC Journal A", slug="rbac-j-a")
    journal_b = _create_journal(client, admin_headers, title="RBAC Journal B", slug="rbac-j-b")

    chief_a = register_user(email="chief.rbac.a@uni.edu")
    coi_chief_a = register_user(email="coi.chief.a@uni.edu")
    assigned_he = register_user(email="assigned.he@uni.edu")
    unassigned_he = register_user(email="unassigned.he@uni.edu")
    chief_b = register_user(email="chief.rbac.b@uni.edu")
    reviewer = register_user(email="reviewer.rbac@uni.edu")
    author = register_user(email="author.rbac@uni.edu")
    outsider = register_user(email="outsider.rbac@uni.edu")

    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=coi_chief_a["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=assigned_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=unassigned_he["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=reviewer["id"], role="reviewer")
    _assign_role(client, admin_headers, journal_id=journal_b["id"], user_id=chief_b["id"], role="chief_editor")

    chief_a_headers = auth_headers_for(email=chief_a["email"])
    coi_chief_a_headers = auth_headers_for(email=coi_chief_a["email"])
    assigned_he_headers = auth_headers_for(email=assigned_he["email"])
    unassigned_he_headers = auth_headers_for(email=unassigned_he["email"])
    chief_b_headers = auth_headers_for(email=chief_b["email"])
    reviewer_headers = auth_headers_for(email=reviewer["email"])
    author_headers = auth_headers_for(email=author["email"])
    outsider_headers = auth_headers_for(email=outsider["email"])

    # Author lists coi_chief_a as co-author (uppercase email to verify case-insensitive COI recusal)
    ms = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_headers,
        title="Self-COI Protected Manuscript",
        abstract="Testing strict plagiarism RBAC and Self-COI recusal.",
        keywords=["rbac", "coi"],
        pdf_bytes=_pdf_with_text(_UNRELATED_PROSE),
        co_authors=[
            {
                "full_name": "Prof. Conflicted Chief",
                "email": "COI.CHIEF.A@UNI.EDU",
                "is_corresponding": False,
            }
        ],
        submit=True,
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/assign-editor",
            headers=chief_a_headers,
            json={"editor_id": assigned_he["id"]},
        ).status_code
        == 200
    )
    assert client.post(f"/api/v1/manuscripts/{ms['id']}/advance-to-review", headers=assigned_he_headers).status_code == 200
    inv = client.post(
        f"/api/v1/manuscripts/{ms['id']}/invitations",
        headers=assigned_he_headers,
        json={"reviewer_id": reviewer["id"]},
    )
    assert inv.status_code == 201
    assert client.post(f"/api/v1/review-invitations/{inv.json()['id']}/accept", headers=reviewer_headers).status_code == 200

    # Authorized callers: Assigned HE, non-COI Chief Editor, System Admin
    report_he = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions/1/plagiarism-checks",
        headers=assigned_he_headers,
    )
    assert report_he.status_code == 201
    report_id = report_he.json()["id"]

    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/versions/1/plagiarism-checks",
            headers=chief_a_headers,
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms['id']}/versions/1/plagiarism-checks",
            headers=admin_headers,
        ).status_code
        == 201
    )
    for ok_headers in (assigned_he_headers, chief_a_headers, admin_headers):
        assert (
            client.get(
                f"/api/v1/manuscripts/{ms['id']}/plagiarism-reports",
                headers=ok_headers,
            ).status_code
            == 200
        )
        assert (
            client.get(
                f"/api/v1/plagiarism-reports/{report_id}",
                headers=ok_headers,
            ).status_code
            == 200
        )

    # Unauthorized & Self-COI recused callers must receive 403 on ALL 3 endpoints
    forbidden_headers_list = [
        author_headers,
        reviewer_headers,
        unassigned_he_headers,
        chief_b_headers,
        outsider_headers,
        coi_chief_a_headers,  # Self-COI recusal!
    ]
    for denied_headers in forbidden_headers_list:
        r_post = client.post(
            f"/api/v1/manuscripts/{ms['id']}/versions/1/plagiarism-checks",
            headers=denied_headers,
        )
        assert r_post.status_code == 403
        assert r_post.json()["code"] == "plagiarism_access_forbidden"

        r_list = client.get(
            f"/api/v1/manuscripts/{ms['id']}/plagiarism-reports",
            headers=denied_headers,
        )
        assert r_list.status_code == 403
        assert r_list.json()["code"] == "plagiarism_access_forbidden"

        r_detail = client.get(
            f"/api/v1/plagiarism-reports/{report_id}",
            headers=denied_headers,
        )
        assert r_detail.status_code == 403
        assert r_detail.json()["code"] == "plagiarism_access_forbidden"


def test_acceptance_quality_gate_for_plagiarism_missing_high_clean_flagged_and_overrides(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    journal = _create_journal(
        client,
        admin_headers,
        title="Strict Plagiarism Gate Journal",
        slug="strict-plag-gate",
        min_reviewers=1,
        require_plagiarism_check=True,
        require_desk_review=False,
    )

    chief = register_user(email="chief.pg@uni.edu")
    coi_chief = register_user(email="coi.chief.pg@uni.edu")
    editor = register_user(email="editor.pg@uni.edu")
    reviewer = register_user(email="reviewer.pg@uni.edu")
    author = register_user(email="author.pg@uni.edu")
    src_author = register_user(email="src.pg@uni.edu")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=coi_chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    chief_headers = auth_headers_for(email=chief["email"])
    coi_chief_headers = auth_headers_for(email=coi_chief["email"])
    editor_headers = auth_headers_for(email=editor["email"])
    reviewer_headers = auth_headers_for(email=reviewer["email"])
    author_headers = auth_headers_for(email=author["email"])
    src_author_headers = auth_headers_for(email=src_author["email"])

    # Seed one corpus source manuscript in the journal
    _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=src_author_headers,
        title="Existing Corpus BFT Paper",
        abstract="Baseline consensus paper.",
        keywords=["bft", "consensus"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
        submit=True,
    )

    def _prepare_reviewed_ms(
        title: str,
        prose: str,
        *,
        co_authors: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        ms = _create_and_upload_manuscript(
            client,
            journal_id=journal["id"],
            author_headers=author_headers,
            title=title,
            abstract="Abstract for acceptance gate test.",
            keywords=["test"],
            pdf_bytes=_pdf_with_text(prose),
            co_authors=co_authors,
            submit=True,
        )
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms['id']}/assign-editor",
                headers=chief_headers,
                json={"editor_id": editor["id"]},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/v1/manuscripts/{ms['id']}/advance-to-review",
                headers=editor_headers,
            ).status_code
            == 200
        )
        _complete_single_review(
            client,
            manuscript_id=ms["id"],
            editor_headers=editor_headers,
            reviewer_id=reviewer["id"],
            reviewer_headers=reviewer_headers,
        )
        return ms

    # --- Scenario A: Missing report blocks accept (409), Chief Editor override succeeds & audits ---
    ms_missing = _prepare_reviewed_ms(
        "Unchecked Manuscript",
        _UNRELATED_PROSE,
        co_authors=[
            {
                "full_name": "Conflicted Chief Co-Author",
                "email": coi_chief["email"],
                "is_corresponding": False,
            }
        ],
    )

    blocked_missing = client.post(
        f"/api/v1/manuscripts/{ms_missing['id']}/decisions",
        headers=editor_headers,
        json={"decision": "accept", "decision_letter": "Accept without plagiarism check."},
    )
    assert blocked_missing.status_code == 409
    assert blocked_missing.json()["code"] == "quality_gate_not_met"
    violations = blocked_missing.json()["details"]["violations"]
    assert any(
        v["gate"] == "plagiarism_check" and v["reason"] == "plagiarism_report_missing"
        for v in violations
    )

    # Handling Editor cannot override -> 403
    he_override = client.post(
        f"/api/v1/manuscripts/{ms_missing['id']}/decisions",
        headers=editor_headers,
        json={
            "decision": "accept",
            "decision_letter": "Trying override.",
            "override_reason": "HE attempting bypass.",
        },
    )
    assert he_override.status_code == 403
    assert he_override.json()["code"] == "quality_gate_override_forbidden"

    # Self-COI recused Chief Editor cannot override plagiarism quality gate -> 403
    coi_chief_override = client.post(
        f"/api/v1/manuscripts/{ms_missing['id']}/decisions",
        headers=coi_chief_headers,
        json={
            "decision": "accept",
            "decision_letter": "Conflicted chief trying to override own co-authored paper.",
            "override_reason": "Self-COI override attempt.",
        },
    )
    assert coi_chief_override.status_code == 403
    assert coi_chief_override.json()["code"] == "editorial_permission_required"

    # Chief Editor without override_reason -> still 409
    chief_missing_no_override = client.post(
        f"/api/v1/manuscripts/{ms_missing['id']}/decisions",
        headers=chief_headers,
        json={"decision": "accept", "decision_letter": "Chief accept without reason."},
    )
    assert chief_missing_no_override.status_code == 409

    # Chief Editor with override_reason -> 201 + audited in decision and status_history
    missing_override_reason = "Invited keynote editorial exempt from local similarity scan."
    chief_override_missing = client.post(
        f"/api/v1/manuscripts/{ms_missing['id']}/decisions",
        headers=chief_headers,
        json={
            "decision": "accept",
            "decision_letter": "Accepted with Chief Editor override.",
            "override_reason": missing_override_reason,
        },
    )
    assert chief_override_missing.status_code == 201, chief_override_missing.text
    assert chief_override_missing.json()["override_reason"] == missing_override_reason
    history_missing = client.get(
        f"/api/v1/manuscripts/{ms_missing['id']}/status-history",
        headers=chief_headers,
    ).json()
    assert missing_override_reason in (history_missing[-1]["note"] or "")

    # --- Scenario B: high_similarity blocks accept (409), System Admin override succeeds ---
    ms_high = _prepare_reviewed_ms("High Similarity Paper", _HIGH_OVERLAP_PROSE)
    high_report = client.post(
        f"/api/v1/manuscripts/{ms_high['id']}/versions/1/plagiarism-checks",
        headers=editor_headers,
    )
    assert high_report.status_code == 201
    assert high_report.json()["status"] == "high_similarity"

    blocked_high = client.post(
        f"/api/v1/manuscripts/{ms_high['id']}/decisions",
        headers=chief_headers,
        json={"decision": "accept", "decision_letter": "Accept despite high similarity."},
    )
    assert blocked_high.status_code == 409
    assert blocked_high.json()["code"] == "quality_gate_not_met"
    high_violations = blocked_high.json()["details"]["violations"]
    assert any(
        v["gate"] == "plagiarism_check"
        and v["reason"] == "high_similarity_detected"
        and v["report_id"] == high_report.json()["id"]
        for v in high_violations
    )

    high_override_reason = "Verified authorized extended conference version with publisher permission."
    override_high = client.post(
        f"/api/v1/manuscripts/{ms_high['id']}/decisions",
        headers=admin_headers,
        json={
            "decision": "accept",
            "decision_letter": "Accepted with documented reuse permission.",
            "override_reason": high_override_reason,
        },
    )
    assert override_high.status_code == 201, override_high.text
    assert override_high.json()["override_reason"] == high_override_reason
    history_high = client.get(
        f"/api/v1/manuscripts/{ms_high['id']}/status-history",
        headers=admin_headers,
    ).json()
    assert high_override_reason in (history_high[-1]["note"] or "")

    # --- Scenario C: clean report passes without override AND stale v1 report blocks v2 ---
    ms_clean = _prepare_reviewed_ms("Clean Novel Paper", _DISTINCT_CLEAN_PROSE)
    clean_v1_report = client.post(
        f"/api/v1/manuscripts/{ms_clean['id']}/versions/1/plagiarism-checks",
        headers=editor_headers,
    )
    assert clean_v1_report.status_code == 201
    assert clean_v1_report.json()["status"] == "clean"

    # First issue minor_revision, upload v2, resubmit, complete round-2 review
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_clean['id']}/decisions",
            headers=editor_headers,
            json={"decision": "minor_revision", "decision_letter": "Upload v2."},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_clean['id']}/versions",
            headers=author_headers,
            files={"file": ("clean_v2.pdf", _pdf_with_text(_DISTINCT_CLEAN_PROSE), "application/pdf")},
        ).status_code
        == 201
    )
    assert client.post(f"/api/v1/manuscripts/{ms_clean['id']}/resubmit", headers=author_headers).status_code == 200
    _complete_single_review(
        client,
        manuscript_id=ms_clean["id"],
        editor_headers=editor_headers,
        reviewer_id=reviewer["id"],
        reviewer_headers=reviewer_headers,
    )

    # Stale v1 clean report must NOT satisfy v2!
    blocked_stale_v1 = client.post(
        f"/api/v1/manuscripts/{ms_clean['id']}/decisions",
        headers=editor_headers,
        json={"decision": "accept", "decision_letter": "Accepting v2 with only v1 report."},
    )
    assert blocked_stale_v1.status_code == 409
    assert blocked_stale_v1.json()["code"] == "quality_gate_not_met"
    assert blocked_stale_v1.json()["details"]["violations"][0]["version_number"] == 2

    # Run clean check on v2 -> Handling Editor accepts without override!
    clean_v2_report = client.post(
        f"/api/v1/manuscripts/{ms_clean['id']}/versions/2/plagiarism-checks",
        headers=editor_headers,
    )
    assert clean_v2_report.status_code == 201
    assert clean_v2_report.json()["status"] == "clean"

    accepted_clean = client.post(
        f"/api/v1/manuscripts/{ms_clean['id']}/decisions",
        headers=editor_headers,
        json={"decision": "accept", "decision_letter": "Accepted after clean v2 scan."},
    )
    assert accepted_clean.status_code == 201, accepted_clean.text
    assert accepted_clean.json()["override_reason"] is None

    # --- Scenario D: flagged report (15.0 <= score < 30.0) passes without override ---
    ms_flagged = _prepare_reviewed_ms("Flagged Moderate Overlap Paper", _MODERATE_OVERLAP_PROSE)
    flagged_report = client.post(
        f"/api/v1/manuscripts/{ms_flagged['id']}/versions/1/plagiarism-checks",
        headers=editor_headers,
    )
    assert flagged_report.status_code == 201
    assert flagged_report.json()["status"] == "flagged", flagged_report.json()

    accepted_flagged = client.post(
        f"/api/v1/manuscripts/{ms_flagged['id']}/decisions",
        headers=editor_headers,
        json={"decision": "accept", "decision_letter": "Flagged score reviewed and accepted."},
    )
    assert accepted_flagged.status_code == 201, accepted_flagged.text
    assert accepted_flagged.json()["override_reason"] is None


def test_corpus_compares_only_latest_version_of_other_manuscripts(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Superseded historical versions (v1) of other manuscripts must be ignored once v2 exists."""
    journal = _create_journal(client, admin_headers, title="Latest Version Corpus Journal", slug="latest-ver-j")
    chief = register_user(email="chief.lv@uni.edu")
    author_other = register_user(email="author.other.lv@uni.edu")
    author_target = register_user(email="author.target.lv@uni.edu")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    chief_headers = auth_headers_for(email=chief["email"])
    author_other_headers = auth_headers_for(email=author_other["email"])
    author_target_headers = auth_headers_for(email=author_target["email"])

    # Corpus manuscript starts at v1 with _CORPUS_SOURCE_PROSE, then revises to v2 with _DISTINCT_CLEAN_PROSE
    other_ms = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_other_headers,
        title="Revised Corpus Manuscript",
        abstract="Revised manuscript replacing earlier text.",
        keywords=["revision"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
        submit=True,
    )
    assert client.post(f"/api/v1/manuscripts/{other_ms['id']}/advance-to-review", headers=chief_headers).status_code == 200
    assert (
        client.post(
            f"/api/v1/manuscripts/{other_ms['id']}/decisions",
            headers=chief_headers,
            json={"decision": "major_revision", "decision_letter": "Rewrite completely."},
        ).status_code
        == 201
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{other_ms['id']}/versions",
            headers=author_other_headers,
            files={"file": ("other_v2.pdf", _pdf_with_text(_DISTINCT_CLEAN_PROSE), "application/pdf")},
        ).status_code
        == 201
    )
    assert client.post(f"/api/v1/manuscripts/{other_ms['id']}/resubmit", headers=author_other_headers).status_code == 200

    # Target matching ONLY the superseded v1 prose must be clean (v1 is ignored!)
    target_matching_stale_v1 = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_target_headers,
        title="Matches Stale V1 Only",
        abstract="Unrelated metadata.",
        keywords=["stale"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
        submit=True,
    )
    stale_report = client.post(
        f"/api/v1/manuscripts/{target_matching_stale_v1['id']}/versions/1/plagiarism-checks",
        headers=chief_headers,
    )
    assert stale_report.status_code == 201, stale_report.text
    assert stale_report.json()["status"] == "clean"
    assert stale_report.json()["similarity_score"] < 15.0

    # Target matching the latest v2 prose must match other_ms at matched_version_number == 2
    target_matching_latest_v2 = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_target_headers,
        title="Matches Latest V2",
        abstract="Hydrothermal manuscript.",
        keywords=["hydrothermal"],
        pdf_bytes=_pdf_with_text(_DISTINCT_CLEAN_PROSE),
        submit=True,
    )
    latest_report = client.post(
        f"/api/v1/manuscripts/{target_matching_latest_v2['id']}/versions/1/plagiarism-checks",
        headers=chief_headers,
    )
    assert latest_report.status_code == 201, latest_report.text
    latest_data = latest_report.json()
    assert latest_data["status"] == "high_similarity"
    assert latest_data["similarity_score"] >= 90.0
    assert latest_data["matched_sources"][0]["matched_manuscript_id"] == other_ms["id"]
    assert latest_data["matched_sources"][0]["matched_version_number"] == 2


def test_service_layer_enforces_exact_thresholds_and_privacy_for_any_provider_and_short_fallback(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """Verify exact 15.0 / 30.0 thresholds, service-enforced masking on custom providers, and <5-word fallback."""
    journal_a = _create_journal(client, admin_headers, title="Boundary Journal A", slug="boundary-j-a")
    journal_b = _create_journal(client, admin_headers, title="Boundary Journal B", slug="boundary-j-b")

    chief_a = register_user(email="chief.bnd.a@uni.edu")
    author = register_user(email="author.bnd@uni.edu")
    _assign_role(client, admin_headers, journal_id=journal_a["id"], user_id=chief_a["id"], role="chief_editor")
    chief_a_headers = auth_headers_for(email=chief_a["email"])
    author_headers = auth_headers_for(email=author["email"])

    sparse_pdf = _pdf_with_text("Short cover page for transmon calibration study.")
    ms_b = _create_and_upload_manuscript(
        client,
        journal_id=journal_b["id"],
        author_headers=author_headers,
        title="TOP_SECRET_CROSS_JOURNAL_TITLE",
        abstract="Quantum transmon lattice calibration across cryogenic resonators.",
        keywords=["quantum", "transmon"],
        pdf_bytes=sparse_pdf,
        submit=True,
    )
    # Short (< 5 words total) metadata fallback on target manuscript
    ms_a = _create_and_upload_manuscript(
        client,
        journal_id=journal_a["id"],
        author_headers=author_headers,
        title="Quantum",
        abstract="Transmon",
        keywords=["lattice"],
        pdf_bytes=sparse_pdf,
        submit=True,
    )

    # 1. Default LocalPlagiarismProvider with <5-word target uses pure TF-IDF fallback (not 40% penalized)
    short_resp = client.post(
        f"/api/v1/manuscripts/{ms_a['id']}/versions/1/plagiarism-checks",
        headers=chief_a_headers,
    )
    assert short_resp.status_code == 201, short_resp.text
    assert short_resp.json()["similarity_score"] >= 35.0
    assert short_resp.json()["potential_double_submission"] is True

    # 2. Swapped PlagiarismProvider returning raw excerpts must still be strictly masked by plagiarism_service
    class _FixedScoreProvider(PlagiarismProvider):
        def __init__(self, fixed_score: float) -> None:
            self.fixed_score = fixed_score

        def check_similarity(
            self,
            *,
            target_document_id: int,
            target_text: str,
            corpus: Sequence[PlagiarismCorpusDocument],
        ) -> PlagiarismCheckResult:
            _ = (target_document_id, target_text)
            return PlagiarismCheckResult(
                similarity_score=self.fixed_score,
                matches=[
                    PlagiarismSourceMatch(
                        document_id=doc.document_id,
                        similarity_score=self.fixed_score,
                        matched_excerpts=["RAW_CONFIDENTIAL_EXCERPT_MUST_BE_MASKED"],
                    )
                    for doc in corpus
                ],
            )

    expected_cases = [
        (14.99, "clean", False),
        (15.0, "flagged", False),
        (29.99, "flagged", False),
        (30.0, "high_similarity", True),
    ]
    app = client.app
    try:
        for score, expected_status, expected_double in expected_cases:
            app.dependency_overrides[get_plagiarism_provider] = (
                lambda s=score: _FixedScoreProvider(s)
            )
            resp = client.post(
                f"/api/v1/manuscripts/{ms_a['id']}/versions/1/plagiarism-checks",
                headers=chief_a_headers,
            )
            assert resp.status_code == 201, resp.text
            body = resp.json()
            assert body["similarity_score"] == score
            assert body["status"] == expected_status
            assert body["potential_double_submission"] is expected_double
            assert len(body["matched_sources"]) == 1
            src = body["matched_sources"][0]
            assert src["source_scope"] == "cross_journal_unpublished"
            assert src["matched_manuscript_id"] is None
            assert src["matched_version_number"] is None
            assert src["journal_id"] is None
            assert src["title"] == "Confidential manuscript in another journal"
            assert src["matched_excerpts"] == []
            assert "RAW_CONFIDENTIAL_EXCERPT_MUST_BE_MASKED" not in resp.text
            assert "TOP_SECRET_CROSS_JOURNAL_TITLE" not in resp.text
            assert f'"matched_manuscript_id":{ms_b["id"]}' not in resp.text.replace(" ", "")
    finally:
        app.dependency_overrides.pop(get_plagiarism_provider, None)


def test_plagiarism_endpoints_require_authentication_and_validate_version_number(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """All plagiarism endpoints require Bearer auth (401) and positive 1-based version_number (422)."""
    unauth_post = client.post("/api/v1/manuscripts/1/versions/1/plagiarism-checks")
    assert unauth_post.status_code == 401

    unauth_list = client.get("/api/v1/manuscripts/1/plagiarism-reports")
    assert unauth_list.status_code == 401

    unauth_detail = client.get("/api/v1/plagiarism-reports/1")
    assert unauth_detail.status_code == 401

    journal = _create_journal(client, admin_headers, title="Validation Journal", slug="val-plag-j")
    chief = register_user(email="chief.val.plag@uni.edu")
    author = register_user(email="author.val.plag@uni.edu")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    chief_headers = auth_headers_for(email=chief["email"])
    author_headers = auth_headers_for(email=author["email"])

    ms = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_headers,
        title="Version Bounds Test Manuscript",
        abstract="Validating positive 1-based version_number bounds.",
        keywords=["validation"],
        pdf_bytes=_pdf_with_text(_UNRELATED_PROSE),
        submit=True,
    )

    zero_post = client.post(
        f"/api/v1/manuscripts/{ms['id']}/versions/0/plagiarism-checks",
        headers=chief_headers,
    )
    assert zero_post.status_code == 422

    zero_list = client.get(
        f"/api/v1/manuscripts/{ms['id']}/plagiarism-reports",
        params={"version_number": 0},
        headers=chief_headers,
    )
    assert zero_list.status_code == 422


def test_acceptance_allowed_with_high_similarity_when_plagiarism_gate_disabled(
    client: TestClient,
    admin_headers: dict[str, str],
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
) -> None:
    """When require_plagiarism_check=False, high_similarity reports do not block acceptance."""
    journal = _create_journal(
        client,
        admin_headers,
        title="Opt-Out Plagiarism Gate Journal",
        slug="opt-out-plag-gate",
        min_reviewers=1,
        require_plagiarism_check=False,
        require_desk_review=False,
    )

    chief = register_user(email="chief.optout@uni.edu")
    editor = register_user(email="editor.optout@uni.edu")
    reviewer = register_user(email="reviewer.optout@uni.edu")
    author = register_user(email="author.optout@uni.edu")
    src_author = register_user(email="src.optout@uni.edu")

    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=chief["id"], role="chief_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=editor["id"], role="handling_editor")
    _assign_role(client, admin_headers, journal_id=journal["id"], user_id=reviewer["id"], role="reviewer")

    chief_headers = auth_headers_for(email=chief["email"])
    editor_headers = auth_headers_for(email=editor["email"])
    reviewer_headers = auth_headers_for(email=reviewer["email"])
    author_headers = auth_headers_for(email=author["email"])
    src_author_headers = auth_headers_for(email=src_author["email"])

    _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=src_author_headers,
        title="Corpus Reference Paper",
        abstract="Reference BFT consensus paper.",
        keywords=["bft", "consensus"],
        pdf_bytes=_pdf_with_text(_CORPUS_SOURCE_PROSE),
        submit=True,
    )

    ms_high = _create_and_upload_manuscript(
        client,
        journal_id=journal["id"],
        author_headers=author_headers,
        title="High Overlap Paper Without Plagiarism Gate",
        abstract="Heavy overlap manuscript in a journal with plagiarism gate disabled.",
        keywords=["consensus"],
        pdf_bytes=_pdf_with_text(_HIGH_OVERLAP_PROSE),
        submit=True,
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_high['id']}/assign-editor",
            headers=chief_headers,
            json={"editor_id": editor["id"]},
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/api/v1/manuscripts/{ms_high['id']}/advance-to-review",
            headers=editor_headers,
        ).status_code
        == 200
    )
    _complete_single_review(
        client,
        manuscript_id=ms_high["id"],
        editor_headers=editor_headers,
        reviewer_id=reviewer["id"],
        reviewer_headers=reviewer_headers,
    )

    report = client.post(
        f"/api/v1/manuscripts/{ms_high['id']}/versions/1/plagiarism-checks",
        headers=editor_headers,
    )
    assert report.status_code == 201, report.text
    assert report.json()["status"] == "high_similarity"
    assert report.json()["similarity_score"] >= 30.0

    accept_resp = client.post(
        f"/api/v1/manuscripts/{ms_high['id']}/decisions",
        headers=editor_headers,
        json={"decision": "accept", "decision_letter": "Accepted with plagiarism gate disabled."},
    )
    assert accept_resp.status_code == 201, accept_resp.text
    assert accept_resp.json()["decision"] == "accept"
    assert accept_resp.json()["override_reason"] is None
