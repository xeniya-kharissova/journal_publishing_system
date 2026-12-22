"""HTTP API tests for Ticket 14d: Research Integrity & Reproducibility Signals in Technical Check."""

from collections.abc import Callable
from typing import Any

from fastapi.testclient import TestClient

from tests.pdf_helpers import build_multipage_searchable_pdf, build_searchable_pdf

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


def test_text_integrity_ignores_multipage_running_headers_footers_and_numeric_tables(
    client: TestClient,
    register_user: Callable[..., dict[str, Any]],
    auth_headers_for: Callable[..., dict[str, str]],
    admin_headers: dict[str, str],
) -> None:
    """Ticket 14g: realistic multi-page scholarly PDFs must not trigger false-positive warnings."""
    journal, author, author_h, _ = _setup_journal_and_users(
        client,
        register_user,
        auth_headers_for,
        admin_headers,
        slug="header-filter",
    )

    manuscript_title = "Empirical Evaluation of Distributed Consensus Protocols in Edge Clusters"
    running_header_even = f"Smith et al. | {journal['title']} — Distributed Systems Track"
    running_header_odd = "Empirical Evaluation of Distributed Consensus..."
    standalone_author_header = "Patel, Chen & Novak | Annual Systems Track"
    boilerplate_line = (
        "Preprint | Open Access | Licensed under Creative Commons CC BY 4.0 | "
        "ISSN 2049-8812 | DOI: 10.1234/jcsr.2026.0042"
    )
    download_footer = "Downloaded from https://journals.example.org/articles/consensus-2026 on 2026-06-15"

    page_bodies = [
        (
            f"{manuscript_title}\n\n"
            "Abstract\n"
            "This study investigates deterministic consensus protocols for heterogeneous edge "
            "environments and reports reproducible performance characteristics across six geographic "
            "regions under controlled fault injection.\n\n"
            "Keywords: distributed systems, consensus, reproducibility\n\n"
            "1. Introduction\n"
            f"{_NORMAL_PROSE_A}"
        ),
        (
            "2. System Architecture and Protocol Design\n"
            f"{_NORMAL_PROSE_B}\n\n"
            "Each replica maintains an append-only write-ahead log backed by NVMe storage while "
            "exchanging signed heartbeat digests over mutually authenticated transport channels."
        ),
        (
            "3. Experimental Methodology\n"
            "We deployed sixteen bare-metal servers across three metropolitan availability zones "
            "and injected asymmetric packet loss, transient clock drift, and sudden leader crashes "
            "while recording end-to-end commit latency distributions."
        ),
        (
            "4. Quantitative Benchmark Results\n"
            "Table 1 summarizes latency and throughput measurements across varying cluster sizes.\n"
            "Cluster  Nodes  Batch  Median_ms  P99_ms  Throughput  Loss_pct\n"
            "Config A  8  64  1.42  2.85  14200  0.01\n"
            "Config A  16  64  1.65  3.12  26800  0.01\n"
            "Config A  32  64  2.11  4.04  49100  0.02\n"
            "Config A  64  64  2.89  5.48  88400  0.02\n"
            "Config B  8  128  1.58  3.01  18900  0.01\n"
            "Config B  16  128  1.84  3.45  34200  0.01\n"
            "Config B  32  128  2.37  4.62  61500  0.02\n"
            "Config B  64  128  3.15  6.10  104200  0.03\n"
            "Config C  8  256  1.92  3.60  22400  0.01\n"
            "Config C  16  256  2.24  4.18  41900  0.02\n"
            "Config C  32  256  2.78  5.31  74800  0.02\n"
            "Config C  64  256  3.64  7.02  121500  0.04\n"
            "Config D  8  512  2.40  4.50  25100  0.02\n"
            "Config D  16  512  2.75  5.12  46300  0.02\n"
            "Config D  32  512  3.31  6.28  82100  0.03\n"
            "Config D  64  512  4.18  8.15  132900  0.04"
        ),
        (
            "5. Discussion and Limitations\n"
            "Increasing batch sizes improves aggregate throughput at the expense of modest tail "
            "latency growth, whereas quorum reconfiguration remains bounded below fifty milliseconds "
            "even during sustained cross-region congestion."
        ),
        (
            "6. Conclusion\n"
            "Deterministic state machine replication remains practical for geo-distributed edge "
            "clusters when transport batching and leader lease timers are tuned jointly.\n\n"
            "References\n"
            "[1] Lamport, L. (1998). The Part-Time Parliament. ACM TOCS.\n"
            "[2] Ongaro, D., & Ousterhout, J. (2014). In Search of an Understandable Consensus Algorithm."
        ),
    ]

    pages: list[str] = []
    for idx, body in enumerate(page_bodies, start=1):
        header = running_header_odd if idx % 2 == 1 else running_header_even
        footer = f"© 2026 Open Science Consortium | Vol. 14, No. 2 | Page {idx}"
        pages.append(
            f"{header}\n"
            f"{standalone_author_header}\n"
            f"{boilerplate_line}\n\n"
            f"{body}\n\n"
            f"{footer}\n"
            f"{download_footer}\n"
        )

    multipage_pdf = build_multipage_searchable_pdf(pages, title_metadata=manuscript_title)
    _, report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title=manuscript_title,
        pdf_bytes=multipage_pdf,
    )
    assert report["status"] == "passed"
    ti_rule = {c["rule"]: c for c in report["checks"]}["text_integrity_anomalies"]
    assert ti_rule["passed"] is True, ti_rule
    assert ti_rule["severity"] == "info"
    assert ti_rule["details"]["tortured_phrases"] == []
    assert ti_rule["details"]["repetitive_blocks_detected"] is False
    assert ti_rule["details"]["repeated_sentences"] == []

    # Confirm genuine duplicated prose sentences (exact threshold = 4 occurrences right after a heading)
    # in a multi-page PDF with headers STILL trigger warning
    dup_sentence = (
        "This duplicated empirical finding appears verbatim across multiple sections without justification."
    )
    pages_with_dup = list(pages)
    pages_with_dup[2] = (
        f"{running_header_odd}\n"
        f"{standalone_author_header}\n"
        f"{boilerplate_line}\n\n"
        "3. Experimental Methodology\n"
        + " ".join([dup_sentence] * 4)
        + "\n\n"
        f"© 2026 Open Science Consortium | Vol. 14, No. 2 | Page 3\n"
        f"{download_footer}\n"
    )
    dup_pdf = build_multipage_searchable_pdf(pages_with_dup, title_metadata=manuscript_title)
    _, dup_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title=f"{manuscript_title} (Duplicated Prose)",
        pdf_bytes=dup_pdf,
    )
    dup_ti = {c["rule"]: c for c in dup_report["checks"]}["text_integrity_anomalies"]
    assert dup_ti["passed"] is False
    assert dup_ti["severity"] == "warning"
    assert dup_ti["details"]["repetitive_blocks_detected"] is True
    assert len(dup_ti["details"]["repeated_sentences"]) >= 1

    # Confirm pure low-entropy fabricated text in a multi-page PDF with headers STILL triggers warning
    pages_with_low_entropy = list(pages)
    pages_with_low_entropy[4] = (
        f"{running_header_odd}\n"
        f"{boilerplate_line}\n\n"
        "5. Discussion and Limitations\n"
        + " ".join(["latency throughput scaling metric"] * 22)
        + "\n\n"
        "© 2026 Open Science Consortium | Vol. 14, No. 2 | Page 5\n"
        f"{download_footer}\n"
    )
    low_entropy_pdf = build_multipage_searchable_pdf(
        pages_with_low_entropy,
        title_metadata=manuscript_title,
    )
    _, low_entropy_report = _submit_and_get_report(
        client,
        journal_id=journal["id"],
        author=author,
        author_h=author_h,
        title=f"{manuscript_title} (Low Entropy)",
        pdf_bytes=low_entropy_pdf,
    )
    le_ti = {c["rule"]: c for c in low_entropy_report["checks"]}["text_integrity_anomalies"]
    assert le_ti["passed"] is False
    assert le_ti["severity"] == "warning"
    assert le_ti["details"]["repetitive_blocks_detected"] is True




