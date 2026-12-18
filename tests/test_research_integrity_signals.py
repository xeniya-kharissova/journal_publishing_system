"""HTTP API tests for Ticket 14d: Research Integrity & Reproducibility Signals in Technical Check."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_searchable_pdf

_NORMAL_PROSE_A = (
    "Modern distributed systems require deterministic fault tolerance, reproducible "
    "benchmarking, low tail latency, and verifiable state machine replication across "
    "geographically dispersed edge clusters. Our experimental architecture evaluates "
    "throughput scaling, quorum reconfiguration, memory overhead, and message complexity "
    "under realistic network partition scenarios across heterogeneous compute nodes."
)
_NORMAL_PROSE_B = (
    "Empirical observations across three distinct regional clusters demonstrate steady "
    "convergence under bounded clock skew, predictable recovery intervals after leader "
    "failover, and linear scalability across varying batch sizes without sacrificing "
    "consistency invariants or increasing tail queue depth during sustained workloads."
)


def _build_manuscript_pdf(
    *,
    title: str = "Empirical Evaluation of Distributed Consensus Protocols",
    body_sections: str = "",
    references: str = "[1] Lamport, L. (1998). The Part-Time Parliament. ACM TOCS.",
) -> bytes:
    """Build a valid searchable scholarly PDF with Abstract, Introduction, and References."""
    text = (
        f"{title}\n\n"
        "Abstract\n"
        "This study investigates deterministic consensus protocols for heterogeneous edge "
        "environments and reports reproducible performance characteristics.\n\n"
        "Keywords: distributed systems, consensus, reproducibility\n\n"
        "1. Introduction\n"
        f"{_NORMAL_PROSE_A}\n\n"
        f"{_NORMAL_PROSE_B}\n\n"
        f"{body_sections}\n\n"
        "References\n"
        f"{references}\n"
    )
    return build_searchable_pdf(text, title_metadata=title)


def _setup_journal_and_users(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
    *,
    slug: str,
    require_technical_check_pass: bool = False,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, str], dict[str, str]]:
    journal_res = client.post(
        "/api/v1/journals",
        headers=admin_headers,
        json={
            "title": f"Journal {slug}",
            "slug": slug,
            "description": "Research integrity verification journal.",
            "scope_keywords": ["distributed systems", "reproducibility"],
        },
    )
    assert journal_res.status_code == 201, journal_res.text
    journal = journal_res.json()

    cfg_res = client.patch(
        f"/api/v1/journals/{journal['id']}/workflow-config",
        headers=admin_headers,
        json={
            "anonymity_mode": "double_anonymous",
            "require_technical_check_pass": require_technical_check_pass,
        },
    )
    assert cfg_res.status_code == 200, cfg_res.text

    chief = register_user(email=f"chief.{slug}@example.org", password="Password123!")
    author = register_user(
        email=f"author.{slug}@example.org",
        password="Password123!",
        full_name="Dr. Hannah Lindqvist",
    )
    member_res = client.post(
        f"/api/v1/journals/{journal['id']}/members",
        headers=admin_headers,
        json={"user_id": chief["id"], "role": "chief_editor"},
    )
    assert member_res.status_code == 201, member_res.text

    chief_h = auth_headers_for(email=chief["email"], password="Password123!")
    author_h = auth_headers_for(email=author["email"], password="Password123!")
    return journal, author, author_h, chief_h


def _submit_and_get_report(
    client: TestClient,
    *,
    journal_id: int,
    author: dict[str, Any],
    author_h: dict[str, str],
    title: str,
    pdf_bytes: bytes,
) -> tuple[int, dict[str, Any]]:
    ms_res = client.post(
        "/api/v1/manuscripts",
        headers=author_h,
        json={
            "journal_id": journal_id,
            "title": title,
            "abstract": "Scholarly abstract evaluating empirical systems behavior.",
            "keywords": ["distributed systems", "reproducibility"],
            "co_authors": [
                {
                    "full_name": author["full_name"],
                    "email": author["email"],
                    "is_corresponding": True,
                    "user_id": author["id"],
                }
            ],
        },
    )
    assert ms_res.status_code == 201, ms_res.text
    ms_id = ms_res.json()["id"]

    up_res = client.post(
        f"/api/v1/manuscripts/{ms_id}/versions",
        headers=author_h,
        files={"file": ("manuscript.pdf", pdf_bytes, "application/pdf")},
    )
    assert up_res.status_code == 201, up_res.text

    sub_res = client.post(f"/api/v1/manuscripts/{ms_id}/submit", headers=author_h)
    assert sub_res.status_code == 200, sub_res.text

    rep_res = client.get(f"/api/v1/manuscripts/{ms_id}/technical-checks", headers=author_h)
    assert rep_res.status_code == 200, rep_res.text
    reports = rep_res.json()
    assert len(reports) == 1
    return ms_id, reports[0]


def test_methodology_and_reproducibility_signals_advisory_and_non_breaking(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    journal, author, author_h, chief_h = _setup_journal_and_users(
        client,
        register_user,
        auth_headers_for,
        admin_headers,
        slug="repro-signals",
        require_technical_check_pass=True,
    )

    # Case 1: Present Methodology, Data/Code Availability, and open-research links
    rich_pdf = _build_manuscript_pdf(
        body_sections=(
            "2. Materials and Methods\n"
            "We benchmarked consensus latency across 16 bare-metal nodes using controlled "
            "fault injection and reproducible container images.\n\n"
            "Data Availability\n"
            "Raw experimental traces are archived on Zenodo at https://zenodo.org/records/1234567 "
            "and mirrored on OSF (https://osf.io/abcd1), Figshare (https://figshare.com/articles/dataset/999), "
            "and Dryad (https://datadryad.org/stash/dataset/doi:10.5061/dryad.example).\n\n"
            "Code Availability\n"
            "Reference implementation is publicly available at https://github.com/open-lab/consensus-bench.\n"
        )
    )
    _, rich_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Reproducible Consensus Benchmarks",
        pdf_bytes=rich_pdf,
    )
    assert rich_report["status"] == "passed"
    by_rule = {c["rule"]: c for c in rich_report["checks"]}
    assert "methodology_and_reproducibility" in by_rule
    repro = by_rule["methodology_and_reproducibility"]
    assert repro["passed"] is True
    assert repro["severity"] == "info"
    assert repro["details"]["has_methodology_section"] is True
    assert repro["details"]["has_data_availability"] is True
    assert repro["details"]["has_code_availability"] is True
    assert repro["details"]["has_reproducibility_signals"] is True
    assert set(repro["details"]["detected_repositories"]) == {
        "dryad",
        "figshare",
        "github",
        "osf",
        "zenodo",
    }
    assert len(repro["details"]["repository_urls"]) == 5

    # Case 2: Absent Methodology and Data/Code Availability — strictly advisory, must NOT fail gate
    minimal_pdf = _build_manuscript_pdf()
    minimal_ms_id, minimal_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Theoretical Essay Without Optional Statements",
        pdf_bytes=minimal_pdf,
    )
    assert minimal_report["status"] == "passed"
    assert all(c["passed"] is True for c in minimal_report["checks"])
    minimal_repro = {c["rule"]: c for c in minimal_report["checks"]}[
        "methodology_and_reproducibility"
    ]
    assert minimal_repro["passed"] is True
    assert minimal_repro["severity"] == "info"
    assert minimal_repro["details"]["has_methodology_section"] is False
    assert minimal_repro["details"]["has_data_availability"] is False
    assert minimal_repro["details"]["has_code_availability"] is False
    assert minimal_repro["details"]["detected_repositories"] == []
    assert minimal_repro["details"]["has_reproducibility_signals"] is False

    # Confirm require_technical_check_pass quality gate still allows advancing to review
    assert (
        client.post(f"/api/v1/manuscripts/{minimal_ms_id}/desk-review", headers=chief_h).status_code
        == 200
    )
    adv = client.post(f"/api/v1/manuscripts/{minimal_ms_id}/advance-to-review", headers=chief_h)
    assert adv.status_code == 200, adv.text
    assert adv.json()["status"] == "under_review"


def test_statistical_sanity_flags_impossible_p_values_and_leaves_valid_clean(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    journal, author, author_h, _ = _setup_journal_and_users(
        client,
        register_user,
        auth_headers_for,
        admin_headers,
        slug="stat-sanity",
    )

    # Case A: Impossible p-values emit a warning rule without failing overall report status
    bad_stats_pdf = _build_manuscript_pdf(
        body_sections=(
            "2. Results\n"
            "Baseline comparison achieved statistical significance (p = 0.03). "
            "However, corrupted table entries reported p = 1.45, p = -0.02, "
            "p-value = 1.8, and p < -0.05 across secondary cohorts.\n"
        )
    )
    _, bad_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Manuscript With Impossible P-Values",
        pdf_bytes=bad_stats_pdf,
    )
    assert bad_report["status"] == "passed"
    stat_rule = {c["rule"]: c for c in bad_report["checks"]}["statistical_sanity"]
    assert stat_rule["passed"] is False
    assert stat_rule["severity"] == "warning"
    assert stat_rule["details"]["valid_p_value_count"] == 1
    flagged = stat_rule["details"]["flagged_p_values"]
    flagged_vals = [item["value"] for item in flagged]
    assert 1.45 in flagged_vals
    assert -0.02 in flagged_vals
    assert 1.8 in flagged_vals
    assert -0.05 in flagged_vals
    reasons = {item["reason"] for item in flagged}
    assert reasons == {"p_value_above_one", "p_value_below_zero"}

    # Case B: Valid p-values, page citations (p. 145), and integer math variables (p = 2) stay clean
    clean_stats_pdf = _build_manuscript_pdf(
        body_sections=(
            "2. Results\n"
            "All primary endpoints reached significance: p = 0.03, p < 0.001, "
            "p <= 0.05, P = 1.0, p = 0.0, and p = 2.4e-5. "
            "We evaluated the L_p norm with p = 2 as defined in Smith (2020, p. 145).\n"
        )
    )
    _, clean_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Manuscript With Valid Statistical Results",
        pdf_bytes=clean_stats_pdf,
    )
    assert clean_report["status"] == "passed"
    assert all(c["passed"] is True for c in clean_report["checks"])
    clean_stat = {c["rule"]: c for c in clean_report["checks"]}["statistical_sanity"]
    assert clean_stat["passed"] is True
    assert clean_stat["severity"] == "info"
    assert clean_stat["details"]["flagged_p_values"] == []
    assert clean_stat["details"]["valid_p_value_count"] >= 5


def test_text_integrity_anomalies_flags_tortured_phrases_and_repetitive_blocks(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    journal, author, author_h, _ = _setup_journal_and_users(
        client,
        register_user,
        auth_headers_for,
        admin_headers,
        slug="text-integrity",
    )

    # Case A: Known scholarly tortured phrases trigger a warning rule
    tortured_pdf = _build_manuscript_pdf(
        body_sections=(
            "2. Related Work\n"
            "Recent advances in counterfeit consciousness and profound neural architectures "
            "process colossal information using an arbitrary woodland classifier to improve "
            "the flag to clamor ratio in bosom peril screening workflows.\n"
        )
    )
    _, tortured_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Tortured Phrase Anomaly Paper",
        pdf_bytes=tortured_pdf,
    )
    assert tortured_report["status"] == "passed"
    ti_rule = {c["rule"]: c for c in tortured_report["checks"]}["text_integrity_anomalies"]
    assert ti_rule["passed"] is False
    assert ti_rule["severity"] == "warning"
    assert set(ti_rule["details"]["tortured_phrases"]) >= {
        "counterfeit consciousness",
        "bosom peril",
        "flag to clamor ratio",
        "colossal information",
        "profound neural",
        "arbitrary woodland",
    }

    # Case B: Severely repetitive / low-entropy fabricated text block triggers a warning rule
    repeated_sentence = (
        "Our proposed optimization model achieves superior benchmark performance across every metric."
    )
    repetitive_pdf = _build_manuscript_pdf(
        body_sections=(
            "2. Experimental Analysis\n"
            + " ".join([repeated_sentence] * 6)
            + "\n"
            + " ".join(["accuracy gain improved"] * 25)
            + "\n"
        )
    )
    _, rep_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Repetitive Block Anomaly Paper",
        pdf_bytes=repetitive_pdf,
    )
    assert rep_report["status"] == "passed"
    rep_rule = {c["rule"]: c for c in rep_report["checks"]}["text_integrity_anomalies"]
    assert rep_rule["passed"] is False
    assert rep_rule["severity"] == "warning"
    assert rep_rule["details"]["repetitive_blocks_detected"] is True
    assert len(rep_rule["details"]["repeated_sentences"]) >= 1

    # Case C: Normal academic prose has zero false positives
    clean_pdf = _build_manuscript_pdf(
        body_sections=(
            "2. Discussion\n"
            "Artificial intelligence and deep neural networks for big data analytics "
            "benefit from random forest ensembles and high signal-to-noise ratio filtering.\n"
        )
    )
    _, clean_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title="Clean Academic Prose Paper",
        pdf_bytes=clean_pdf,
    )
    assert clean_report["status"] == "passed"
    assert all(c["passed"] is True for c in clean_report["checks"])
    clean_ti = {c["rule"]: c for c in clean_report["checks"]}["text_integrity_anomalies"]
    assert clean_ti["passed"] is True
    assert clean_ti["severity"] == "info"
    assert clean_ti["details"]["tortured_phrases"] == []
    assert clean_ti["details"]["repetitive_blocks_detected"] is False


