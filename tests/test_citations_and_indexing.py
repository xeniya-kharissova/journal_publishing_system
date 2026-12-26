"""HTTP API tests for Citation Export (BibTeX, RIS, CSL-JSON) and Metadata Indexing Feed (Ticket 12)."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.models.manuscript import Manuscript
from app.services.citation_service import split_author_name

from tests.test_publishing_and_public_reader import (
    _build_pdf_with_lines,
    _setup_journal_and_roles,
)


def _create_and_publish_article(
    client: TestClient,
    ctx: dict[str, Any],
    *,
    title: str,
    abstract: str,
    keywords: list[str],
    co_authors: list[dict[str, Any]],
    volume_number: int = 1,
    volume_year: int = 2026,
    issue_number: int = 1,
    issue_title: str = "Spring Issue",
    page_range: str = "15-32",
    publish_issue: bool = True,
    publish_article: bool = True,
) -> dict[str, Any]:
    """Create a manuscript with co-authors, advance through workflow, and optionally publish it."""
    journal_id = ctx["journal"]["id"]

    # Reuse or create volume
    vols = client.get(
        f"/api/v1/journals/{journal_id}/volumes",
        headers=ctx["chief_headers"],
    ).json()
    vol = next((v for v in vols if v["number"] == volume_number), None)
    if vol is None:
        vol_resp = client.post(
            f"/api/v1/journals/{journal_id}/volumes",
            headers=ctx["chief_headers"],
            json={"number": volume_number, "year": volume_year, "title": f"Volume {volume_number}"},
        )
        assert vol_resp.status_code == 201, vol_resp.text
        vol = vol_resp.json()

    # Reuse or create issue
    issues = client.get(
        f"/api/v1/journals/{journal_id}/volumes/{vol['id']}/issues",
        headers=ctx["chief_headers"],
    ).json()
    issue = next((i for i in issues if i["number"] == issue_number), None)
    if issue is None:
        issue_resp = client.post(
            f"/api/v1/journals/{journal_id}/volumes/{vol['id']}/issues",
            headers=ctx["chief_headers"],
            json={
                "number": issue_number,
                "title": issue_title,
                "status": "published" if publish_issue else "draft",
            },
        )
        assert issue_resp.status_code == 201, issue_resp.text
        issue = issue_resp.json()

    # Create draft manuscript
    draft_resp = client.post(
        "/api/v1/manuscripts",
        headers=ctx["author_headers"],
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": abstract,
            "keywords": keywords,
            "subject_area": "Computer Science",
            "co_authors": co_authors,
        },
    )
    assert draft_resp.status_code == 201, draft_resp.text
    manuscript = draft_resp.json()
    manuscript_id = manuscript["id"]

    # Upload searchable PDF v1
    pdf_bytes = _build_pdf_with_lines(
        [
            title,
            "Abstract",
            abstract,
            "1. Introduction",
            "This study investigates scholarly publishing workflows and reproducible citation exports.",
            "References",
            "[1] Doe, J. (2025). Open Scholarship Standards. Journal of Science.",
        ]
    )
    upload_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/versions",
        headers=ctx["author_headers"],
        files={"file": ("paper.pdf", pdf_bytes, "application/pdf")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    if not publish_article:
        return {"manuscript": manuscript, "volume": vol, "issue": issue}

    # Submit -> assign editor -> advance to under_review -> invite/accept/submit review -> accept -> production -> publish
    assert client.post(
        f"/api/v1/manuscripts/{manuscript_id}/submit",
        headers=ctx["author_headers"],
    ).status_code == 200

    assert client.post(
        f"/api/v1/manuscripts/{manuscript_id}/assign-editor",
        headers=ctx["chief_headers"],
        json={"editor_id": ctx["editor"]["id"]},
    ).status_code == 200

    assert client.post(
        f"/api/v1/manuscripts/{manuscript_id}/advance-to-review",
        headers=ctx["editor_headers"],
        json={"note": "Ready for peer review"},
    ).status_code == 200

    inv_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/invitations",
        headers=ctx["editor_headers"],
        json={"reviewer_id": ctx["reviewer"]["id"]},
    )
    assert inv_resp.status_code == 201, inv_resp.text
    inv_id = inv_resp.json()["id"]

    assert client.post(
        f"/api/v1/review-invitations/{inv_id}/accept",
        headers=ctx["reviewer_headers"],
    ).status_code == 200

    rev_resp = client.post(
        f"/api/v1/review-invitations/{inv_id}/review",
        headers=ctx["reviewer_headers"],
        json={
            "originality_score": 5,
            "methodology_score": 5,
            "clarity_score": 5,
            "significance_score": 5,
            "recommendation": "accept",
            "comments_to_author": "Excellent work.",
            "confidential_comments_to_editor": "Ready to publish.",
        },
    )
    assert rev_resp.status_code == 201, rev_resp.text

    dec_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/decisions",
        headers=ctx["editor_headers"],
        json={"decision": "accept", "decision_letter": "Accepted for publication."},
    )
    assert dec_resp.status_code == 201, dec_resp.text

    prod_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/production",
        headers=ctx["chief_headers"],
        json={"issue_id": issue["id"], "page_range": page_range},
    )
    assert prod_resp.status_code == 200, prod_resp.text

    pub_resp = client.post(
        f"/api/v1/manuscripts/{manuscript_id}/publish",
        headers=ctx["chief_headers"],
        json={"note": "Published"},
    )
    assert pub_resp.status_code == 200, pub_resp.text
    return {"manuscript": pub_resp.json(), "volume": vol, "issue": issue}


def test_bibtex_citation_export_for_published_article_and_404_for_unpublished(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Public BibTeX export returns valid @article entry; unpublished/nonexistent articles return 404."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-cite",
        title="Journal of Computing & Citations",
        doi_prefix="10.5555",
    )

    published = _create_and_publish_article(
        client,
        ctx,
        title="Consensus Protocols in Distributed Ledgers",
        abstract="We analyze fault-tolerant consensus protocols for high-throughput systems.",
        keywords=["consensus", "distributed systems"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Ada Lovelace",
                "email": "ada@example.edu",
                "affiliation": "Analytical Engine Lab",
                "is_corresponding": True,
            },
            {
                "author_order": 2,
                "full_name": "Alan Turing",
                "email": "alan@example.edu",
                "affiliation": "Bletchley Institute",
                "is_corresponding": False,
            },
        ],
        volume_number=4,
        volume_year=2026,
        issue_number=2,
        page_range="101-124",
    )
    article = published["manuscript"]
    article_id = article["id"]

    # Query parameter form (unauthenticated)
    resp = client.get(f"/api/v1/public/articles/{article_id}/citation", params={"format": "bibtex"})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/x-bibtex")
    assert f"article-{article_id}.bib" in resp.headers.get("content-disposition", "")

    body = resp.text
    assert body.startswith("@article{")
    assert body.rstrip().endswith("}")
    assert "title = {Consensus Protocols in Distributed Ledgers}" in body
    assert "author = {Lovelace, Ada and Turing, Alan}" in body
    assert "journal = {Journal of Computing \\& Citations}" in body
    assert "issn = {2049-3630}" in body
    assert "volume = {4}" in body
    assert "number = {2}" in body
    assert "pages = {101-124}" in body
    assert f"year = {{{article['published_at'][:4]}}}" in body
    assert f"doi = {{{article['doi']}}}" in body

    # Dedicated path shortcut returns identical BibTeX payload
    path_resp = client.get(f"/api/v1/public/articles/{article_id}/citation/bibtex")
    assert path_resp.status_code == 200
    assert path_resp.headers["content-type"].startswith("application/x-bibtex")
    assert path_resp.text == body

    # Unpublished manuscript returns 404
    draft = _create_and_publish_article(
        client,
        ctx,
        title="Unpublished Draft Manuscript",
        abstract="Still in draft.",
        keywords=["draft"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Ada Lovelace",
                "email": "ada@example.edu",
                "is_corresponding": True,
            }
        ],
        publish_article=False,
    )
    draft_id = draft["manuscript"]["id"]
    for url in (
        f"/api/v1/public/articles/{draft_id}/citation?format=bibtex",
        f"/api/v1/public/articles/{draft_id}/citation/bibtex",
        "/api/v1/public/articles/999999/citation?format=bibtex",
    ):
        missing = client.get(url)
        assert missing.status_code == 404, f"Expected 404 for {url}, got {missing.status_code}"
        assert missing.json()["code"] == "article_not_found"


def test_ris_citation_export_syntax_and_fields(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Public RIS export returns valid TY/ER record with ordered authors, pages, ISSN, and DOI."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-ris",
        title="Journal of Formal Methods",
        doi_prefix="10.7777",
    )

    published = _create_and_publish_article(
        client,
        ctx,
        title="Verified Compilers for Embedded Systems",
        abstract="We present a verified compiler pipeline for resource-constrained targets.",
        keywords=["compilers", "formal verification"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Grace Hopper",
                "email": "grace@example.edu",
                "affiliation": "Navy Computing Lab",
                "is_corresponding": True,
            },
            {
                "author_order": 2,
                "full_name": "Edsger Dijkstra",
                "email": "edsger@example.edu",
                "affiliation": "Eindhoven Tech",
                "is_corresponding": False,
            },
        ],
        volume_number=7,
        volume_year=2026,
        issue_number=3,
        page_range="45-78",
    )
    article = published["manuscript"]
    article_id = article["id"]

    resp = client.get(f"/api/v1/public/articles/{article_id}/citation", params={"format": "ris"})
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/x-research-info-systems")
    assert f"article-{article_id}.ris" in resp.headers.get("content-disposition", "")

    lines = [line for line in resp.text.splitlines() if line]
    assert lines[0] == "TY  - JOUR"
    assert lines[-1] == "ER  - "
    assert "TI  - Verified Compilers for Embedded Systems" in lines
    assert "JO  - Journal of Formal Methods" in lines
    assert "SN  - 2049-3630" in lines
    assert "VL  - 7" in lines
    assert "IS  - 3" in lines
    assert "SP  - 45" in lines
    assert "EP  - 78" in lines
    assert f"PY  - {article['published_at'][:4]}" in lines
    assert f"DO  - {article['doi']}" in lines

    au_lines = [line for line in lines if line.startswith("AU  - ")]
    assert au_lines == ["AU  - Hopper, Grace", "AU  - Dijkstra, Edsger"]

    # Dedicated path matches query parameter output
    path_resp = client.get(f"/api/v1/public/articles/{article_id}/citation/ris")
    assert path_resp.status_code == 200
    assert path_resp.headers["content-type"].startswith("application/x-research-info-systems")
    assert path_resp.text == resp.text


def test_csl_json_citation_export_and_visibility_boundaries(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Public CSL-JSON export returns valid CSL-JSON; draft issues, inactive journals, and bad formats fail cleanly."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="jcs-csl",
        title="Journal of Applied Semantics",
        doi_prefix="10.8888",
    )

    published = _create_and_publish_article(
        client,
        ctx,
        title="Graph Embeddings for Scholarly Knowledge Bases",
        abstract="We evaluate hyperbolic embeddings on large citation graphs.",
        keywords=["knowledge graphs", "embeddings"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Marie Curie",
                "email": "marie@example.edu",
                "affiliation": "Paris Lab",
                "is_corresponding": True,
            },
            {
                "author_order": 2,
                "full_name": "Aristotle",
                "email": "aristotle@example.edu",
                "affiliation": "Lyceum",
                "is_corresponding": False,
            },
        ],
        volume_number=2,
        volume_year=2026,
        issue_number=1,
        page_range="1-18",
    )
    article = published["manuscript"]
    article_id = article["id"]

    resp = client.get(
        f"/api/v1/public/articles/{article_id}/citation",
        params={"format": "csl-json"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/vnd.citationstyles.csl+json")
    assert f"article-{article_id}.csl.json" in resp.headers.get("content-disposition", "")

    data = resp.json()
    assert data["type"] == "article-journal"
    assert data["title"] == "Graph Embeddings for Scholarly Knowledge Bases"
    assert data["container-title"] == "Journal of Applied Semantics"
    assert data["ISSN"] == "2049-3630"
    assert data["volume"] == "2"
    assert data["issue"] == "1"
    assert data["page"] == "1-18"
    assert data["DOI"] == article["doi"]
    assert data["URL"] == f"https://doi.org/{article['doi']}"
    assert data["issued"]["date-parts"][0][0] == int(article["published_at"][:4])
    assert data["author"] == [
        {"family": "Curie", "given": "Marie"},
        {"literal": "Aristotle"},
    ]

    # Dedicated path matches query parameter output
    path_resp = client.get(f"/api/v1/public/articles/{article_id}/citation/csl-json")
    assert path_resp.status_code == 200
    assert path_resp.headers["content-type"].startswith("application/vnd.citationstyles.csl+json")
    assert path_resp.json() == data

    # Unsupported format returns 422
    bad_fmt = client.get(
        f"/api/v1/public/articles/{article_id}/citation",
        params={"format": "endnote"},
    )
    assert bad_fmt.status_code == 422

    # Article published in a draft issue must not leak (returns 404 across all formats)
    in_draft_issue = _create_and_publish_article(
        client,
        ctx,
        title="Embargoed Article in Draft Issue",
        abstract="Assigned to a draft issue before release.",
        keywords=["embargo"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Marie Curie",
                "email": "marie@example.edu",
                "is_corresponding": True,
            }
        ],
        volume_number=2,
        volume_year=2026,
        issue_number=2,
        publish_issue=False,
        publish_article=True,
    )
    embargoed_id = in_draft_issue["manuscript"]["id"]
    for fmt in ("bibtex", "ris", "csl-json"):
        hidden = client.get(f"/api/v1/public/articles/{embargoed_id}/citation/{fmt}")
        assert hidden.status_code == 404
        assert hidden.json()["code"] == "article_not_found"


def test_indexing_feed_structure_unpublished_exclusion_and_journal_filter(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """GET /api/v1/indexing/articles returns OAI-PMH/Crossref records for published articles only."""
    ctx_a = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="j-alpha",
        title="Journal Alpha",
        doi_prefix="10.1111",
    )
    ctx_b = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="j-beta",
        title="Journal Beta",
        doi_prefix="10.2222",
    )

    pub_a = _create_and_publish_article(
        client,
        ctx_a,
        title="Alpha Published Study",
        abstract="Published in Alpha.",
        keywords=["alpha", "systems"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Katherine Johnson",
                "email": "katherine@example.edu",
                "affiliation": "NASA Langley",
                "orcid": "0000-0002-1825-0097",
                "is_corresponding": True,
            }
        ],
        volume_number=1,
        volume_year=2026,
        issue_number=1,
        page_range="10-20",
    )
    pub_b = _create_and_publish_article(
        client,
        ctx_b,
        title="Beta Published Study",
        abstract="Published in Beta.",
        keywords=["beta", "networks"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Claude Shannon",
                "email": "claude@example.edu",
                "affiliation": "Bell Labs",
                "is_corresponding": True,
            }
        ],
        volume_number=3,
        volume_year=2026,
        issue_number=2,
        page_range="55-70",
    )
    # Unpublished draft + article in draft issue must NOT appear in indexing feed
    _create_and_publish_article(
        client,
        ctx_a,
        title="Alpha Unpublished Draft",
        abstract="Draft only.",
        keywords=["draft"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Katherine Johnson",
                "email": "katherine@example.edu",
                "is_corresponding": True,
            }
        ],
        publish_article=False,
    )
    _create_and_publish_article(
        client,
        ctx_a,
        title="Alpha Draft Issue Article",
        abstract="In unreleased draft issue.",
        keywords=["embargo"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Katherine Johnson",
                "email": "katherine@example.edu",
                "is_corresponding": True,
            }
        ],
        volume_number=1,
        volume_year=2026,
        issue_number=2,
        publish_issue=False,
        publish_article=True,
    )

    resp = client.get("/api/v1/indexing/articles")
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["page"] == 1
    assert payload["page_size"] == 20
    assert payload["total"] == 2
    returned_ids = {item["article_id"] for item in payload["items"]}
    assert returned_ids == {pub_a["manuscript"]["id"], pub_b["manuscript"]["id"]}

    alpha_item = next(i for i in payload["items"] if i["article_id"] == pub_a["manuscript"]["id"])
    assert alpha_item["oai_identifier"] == f"oai:scholarly-journal:j-alpha:article/{pub_a['manuscript']['id']}"
    assert alpha_item["set_spec"] == "j-alpha"
    assert alpha_item["type"] == "journal-article"
    assert alpha_item["doi"] == pub_a["manuscript"]["doi"]
    assert alpha_item["title"] == "Alpha Published Study"
    assert alpha_item["volume"] == 1
    assert alpha_item["issue"] == 1
    assert alpha_item["page_range"] == "10-20"
    assert alpha_item["journal"]["slug"] == "j-alpha"
    assert alpha_item["journal"]["issn"] == "2049-3630"
    assert alpha_item["authors"][0]["family"] == "Johnson"
    assert alpha_item["authors"][0]["given"] == "Katherine"
    assert alpha_item["authors"][0]["orcid"] == "0000-0002-1825-0097"
    assert alpha_item["urls"]["bibtex"].endswith(f"/articles/{pub_a['manuscript']['id']}/citation/bibtex")
    assert alpha_item["urls"]["ris"].endswith(f"/articles/{pub_a['manuscript']['id']}/citation/ris")
    assert alpha_item["urls"]["csl_json"].endswith(f"/articles/{pub_a['manuscript']['id']}/citation/csl-json")

    # Filter by journal_slug
    filtered = client.get("/api/v1/indexing/articles", params={"journal_slug": "j-beta"})
    assert filtered.status_code == 200
    assert filtered.json()["total"] == 1
    assert filtered.json()["items"][0]["article_id"] == pub_b["manuscript"]["id"]

    # Deactivating Journal Beta removes its published articles from both indexing feed and citation exports
    deact = client.patch(
        f"/api/v1/journals/{ctx_b['journal']['id']}",
        headers=admin_headers,
        json={"is_active": False},
    )
    assert deact.status_code == 200, deact.text

    after_deact = client.get("/api/v1/indexing/articles")
    assert after_deact.status_code == 200
    assert after_deact.json()["total"] == 1
    assert after_deact.json()["items"][0]["article_id"] == pub_a["manuscript"]["id"]

    hidden_beta = client.get(
        f"/api/v1/public/articles/{pub_b['manuscript']['id']}/citation/bibtex"
    )
    assert hidden_beta.status_code == 404
    assert hidden_beta.json()["code"] == "article_not_found"


def test_indexing_feed_date_filtering_pagination_and_validation(
    client: TestClient,
    db_session: Session,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """GET /api/v1/indexing/articles supports inclusive from_date/until_date filtering and pagination."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="j-dates",
        title="Journal of Temporal Data",
        doi_prefix="10.3333",
    )

    art1 = _create_and_publish_article(
        client,
        ctx,
        title="Paper 2024",
        abstract="Published in 2024.",
        keywords=["2024"],
        co_authors=[{"author_order": 1, "full_name": "Author One", "email": "a1@example.edu", "is_corresponding": True}],
    )["manuscript"]
    art2 = _create_and_publish_article(
        client,
        ctx,
        title="Paper 2025",
        abstract="Published in 2025.",
        keywords=["2025"],
        co_authors=[{"author_order": 1, "full_name": "Author Two", "email": "a2@example.edu", "is_corresponding": True}],
    )["manuscript"]
    art3 = _create_and_publish_article(
        client,
        ctx,
        title="Paper 2026",
        abstract="Published in 2026.",
        keywords=["2026"],
        co_authors=[{"author_order": 1, "full_name": "Author Three", "email": "a3@example.edu", "is_corresponding": True}],
    )["manuscript"]

    # Set distinct deterministic publication timestamps for date-range filter verification
    t1 = datetime(2024, 3, 15, 10, 0, 0, tzinfo=UTC)
    t2 = datetime(2025, 6, 20, 14, 30, 0, tzinfo=UTC)
    t3 = datetime(2026, 9, 5, 18, 45, 0, tzinfo=UTC)
    for art_id, ts in ((art1["id"], t1), (art2["id"], t2), (art3["id"], t3)):
        ms = db_session.get(Manuscript, art_id)
        assert ms is not None
        ms.published_at = ts
    db_session.commit()

    # Date-only inclusive bounds (until_date=2025-06-20 must include 2025-06-20T14:30:00Z)
    mid_resp = client.get(
        "/api/v1/indexing/articles",
        params={"from_date": "2025-01-01", "until_date": "2025-06-20"},
    )
    assert mid_resp.status_code == 200, mid_resp.text
    assert mid_resp.json()["total"] == 1
    assert mid_resp.json()["items"][0]["article_id"] == art2["id"]

    # ISO datetime bounds
    since_resp = client.get(
        "/api/v1/indexing/articles",
        params={"from_date": (t2 + timedelta(seconds=1)).isoformat()},
    )
    assert since_resp.status_code == 200
    assert since_resp.json()["total"] == 1
    assert since_resp.json()["items"][0]["article_id"] == art3["id"]

    # Pagination
    page1 = client.get("/api/v1/indexing/articles", params={"page": 1, "page_size": 2})
    assert page1.status_code == 200
    assert page1.json()["total"] == 3
    assert len(page1.json()["items"]) == 2

    page2 = client.get("/api/v1/indexing/articles", params={"page": 2, "page_size": 2})
    assert page2.status_code == 200
    assert page2.json()["total"] == 3
    assert len(page2.json()["items"]) == 1

    # Invalid date range (from_date > until_date) returns 400
    bad_range = client.get(
        "/api/v1/indexing/articles",
        params={"from_date": "2026-01-01", "until_date": "2025-01-01"},
    )
    assert bad_range.status_code == 400
    assert bad_range.json()["code"] == "invalid_date_range"

    # Malformed date string returns 400
    bad_fmt = client.get("/api/v1/indexing/articles", params={"from_date": "not-a-date"})
    assert bad_fmt.status_code == 400
    assert bad_fmt.json()["code"] == "invalid_date_format"


def test_split_author_name_strips_honorific_prefixes_and_preserves_edge_cases() -> None:
    """split_author_name strips leading honorifics while preserving multi-word names and safe fallbacks."""
    assert split_author_name("Dr. Kenji Takahashi") == ("Takahashi", "Kenji")
    assert split_author_name("Prof. Dr. Claire Moreau") == ("Moreau", "Claire")
    assert split_author_name("Takahashi, Dr. Kenji") == ("Takahashi", "Kenji")
    assert split_author_name("Dr. Mary Ann Smith") == ("Smith", "Mary Ann")

    # Case-insensitivity, optional trailing dot, and full honorific list
    assert split_author_name("dr kenji takahashi") == ("takahashi", "kenji")
    assert split_author_name("PROFESSOR Ada Lovelace") == ("Lovelace", "Ada")
    assert split_author_name("Mr. John Doe") == ("Doe", "John")
    assert split_author_name("Mrs Jane Doe") == ("Doe", "Jane")
    assert split_author_name("Ms. Alice Smith") == ("Smith", "Alice")
    assert split_author_name("Mx Alex Taylor") == ("Taylor", "Alex")
    assert split_author_name("Sir Isaac Newton") == ("Newton", "Isaac")
    assert split_author_name("Rev. Dr. Martin Luther King") == ("King", "Martin Luther")

    # Comma-formatted names with stacked or honorific-only given parts
    assert split_author_name("Moreau, Prof. Dr. Claire") == ("Moreau", "Claire")
    assert split_author_name("Smith, Dr. Mary Ann") == ("Smith", "Mary Ann")
    assert split_author_name("Takahashi, Dr.") == ("Takahashi", None)

    # Names starting with letters that happen to match an honorific prefix are not stripped
    assert split_author_name("Drew Barrymore") == ("Barrymore", "Drew")
    assert split_author_name("Siri Lind") == ("Lind", "Siri")

    # Single name after honorific and safe fallback when stripping would leave empty text
    assert split_author_name("Dr. Aristotle") == ("Aristotle", None)
    assert split_author_name("Dr.") == ("Dr.", None)
    assert split_author_name("Prof. Dr.") == ("Prof. Dr.", None)


def test_citation_exports_and_indexing_strip_author_honorifics_while_preserving_display_names(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """BibTeX, RIS, CSL-JSON, and /indexing/articles strip honorifics while public display names stay intact."""
    ctx = _setup_journal_and_roles(
        client,
        register_user=register_user,
        auth_headers_for=auth_headers_for,
        admin_headers=admin_headers,
        slug="j-honorifics",
        title="Journal of Clean Citations",
        doi_prefix="10.4444",
    )

    published = _create_and_publish_article(
        client,
        ctx,
        title="Clean Bibliographic Author Names",
        abstract="Verifies honorific stripping across all citation export formats and indexing metadata.",
        keywords=["citations", "metadata"],
        co_authors=[
            {
                "author_order": 1,
                "full_name": "Dr. Kenji Takahashi",
                "email": "kenji@example.edu",
                "affiliation": "Tokyo Institute",
                "is_corresponding": True,
            },
            {
                "author_order": 2,
                "full_name": "Prof. Dr. Claire Moreau",
                "email": "claire@example.edu",
                "affiliation": "Sorbonne Lab",
                "is_corresponding": False,
            },
            {
                "author_order": 3,
                "full_name": "Takahashi, Dr. Kenji",
                "email": "kenji2@example.edu",
                "affiliation": "Kyoto Institute",
                "is_corresponding": False,
            },
            {
                "author_order": 4,
                "full_name": "Dr. Mary Ann Smith",
                "email": "mary@example.edu",
                "affiliation": "Oxford Lab",
                "is_corresponding": False,
            },
        ],
        volume_number=1,
        volume_year=2026,
        issue_number=1,
        page_range="1-12",
    )
    article_id = published["manuscript"]["id"]

    # BibTeX
    bib_resp = client.get(f"/api/v1/public/articles/{article_id}/citation/bibtex")
    assert bib_resp.status_code == 200, bib_resp.text
    assert (
        "author = {Takahashi, Kenji and Moreau, Claire and Takahashi, Kenji and Smith, Mary Ann}"
        in bib_resp.text
    )

    # RIS
    ris_resp = client.get(f"/api/v1/public/articles/{article_id}/citation/ris")
    assert ris_resp.status_code == 200, ris_resp.text
    au_lines = [line for line in ris_resp.text.splitlines() if line.startswith("AU  - ")]
    assert au_lines == [
        "AU  - Takahashi, Kenji",
        "AU  - Moreau, Claire",
        "AU  - Takahashi, Kenji",
        "AU  - Smith, Mary Ann",
    ]

    # CSL-JSON
    csl_resp = client.get(f"/api/v1/public/articles/{article_id}/citation/csl-json")
    assert csl_resp.status_code == 200, csl_resp.text
    assert csl_resp.json()["author"] == [
        {"family": "Takahashi", "given": "Kenji"},
        {"family": "Moreau", "given": "Claire"},
        {"family": "Takahashi", "given": "Kenji"},
        {"family": "Smith", "given": "Mary Ann"},
    ]

    # /api/v1/indexing/articles
    idx_resp = client.get("/api/v1/indexing/articles", params={"journal_slug": "j-honorifics"})
    assert idx_resp.status_code == 200, idx_resp.text
    idx_authors = idx_resp.json()["items"][0]["authors"]
    assert [(a["family"], a["given"]) for a in idx_authors] == [
        ("Takahashi", "Kenji"),
        ("Moreau", "Claire"),
        ("Takahashi", "Kenji"),
        ("Smith", "Mary Ann"),
    ]
    assert [a["full_name"] for a in idx_authors] == [
        "Dr. Kenji Takahashi",
        "Prof. Dr. Claire Moreau",
        "Takahashi, Dr. Kenji",
        "Dr. Mary Ann Smith",
    ]

    # Public article display names remain untouched
    public_resp = client.get(f"/api/v1/public/articles/{article_id}")
    assert public_resp.status_code == 200, public_resp.text
    assert [a["full_name"] for a in public_resp.json()["authors"]] == [
        "Dr. Kenji Takahashi",
        "Prof. Dr. Claire Moreau",
        "Takahashi, Dr. Kenji",
        "Dr. Mary Ann Smith",
    ]
