"""Unit tests for the pure-Python citation and bibliography consistency parser."""

from app.adapters.citation_parser import parse_citations_and_references


def test_clean_numeric_citations_including_lists_and_ranges() -> None:
    """Numeric in-text citations ([1], [1, 2], [1-3]) match numbered References cleanly."""
    text = """
    1. Introduction
    Prior distributed consensus systems [1] and state machine replication [1, 2] have been
    widely studied [1-3].

    References
    [1] Lamport, L. (1998). The part-time parliament. ACM Transactions on Computer Systems. https://doi.org/10.1145/279227.279229
    [2] Ongaro, D., & Ousterhout, J. (2014). In search of an understandable consensus algorithm. USENIX ATC. doi:10.5555/2643634.2643666
    [3] Castro, M., & Liskov, B. (1999). Practical Byzantine fault tolerance. OSDI. 10.1145/357172.357176
    """

    result = parse_citations_and_references(text)

    assert result.detected_style == "numeric"
    assert len(result.references) == 3
    assert len(result.in_text_citations) >= 3
    assert result.unmatched_in_text_citations == []
    assert result.uncited_references == []
    assert result.format_mismatches == []

    assert result.references[0].label == 1
    assert result.references[0].doi == "10.1145/279227.279229"
    assert result.references[0].year == 1998
    assert result.references[0].first_author == "Lamport"

    assert result.references[1].label == 2
    assert result.references[1].doi == "10.5555/2643634.2643666"
    assert result.references[1].year == 2014

    assert result.references[2].label == 3
    assert result.references[2].doi == "10.1145/357172.357176"
    assert result.references[2].year == 1999


def test_clean_author_year_citations_and_bibliography() -> None:
    """Author-year citations ((Smith, 2023), (Jones et al., 2022)) match Bibliography cleanly."""
    text = """
    Introduction
    Recent benchmarks (Smith, 2023) build on earlier findings (Jones et al., 2022) and
    comparative evaluations (Smith, 2023; Doe & Roe, 2021).

    Bibliography
    Doe, A., & Roe, B. (2021). Comparative evaluation of scholarly indexing pipelines. Journal of Data Science. https://doi.org/10.1000/jds.2021.01
    Jones, C., Patel, R., & Lin, M. (2022). Scalable peer review workflows. Information Systems. doi:10.1000/is.2022.44
    Smith, J. (2023). Modern citation validation benchmarks. Computing Review. 10.1000/cr.2023.99
    """

    result = parse_citations_and_references(text)

    assert result.detected_style == "author_year"
    assert len(result.references) == 3
    assert result.unmatched_in_text_citations == []
    assert result.uncited_references == []
    assert result.format_mismatches == []
    assert {ref.doi for ref in result.references} == {
        "10.1000/jds.2021.01",
        "10.1000/is.2022.44",
        "10.1000/cr.2023.99",
    }


def test_detects_unmatched_in_text_citations_and_uncited_references() -> None:
    """Flags citations missing from References and bibliography entries never cited in text."""
    text = """
    Body
    We follow standard methodology [1] and extend the framework [4].

    References
    [1] Smith, J. (2020). Foundational methods in distributed storage. ACM Press.
    [2] Brown, K. (2021). Uncited background survey on cloud databases. IEEE Press.
    """

    result = parse_citations_and_references(text)

    assert result.unmatched_in_text_citations == ["[4]"]
    assert len(result.uncited_references) == 1
    assert result.uncited_references[0].index == 2
    assert result.uncited_references[0].label == 2


def test_detects_format_mismatches_mixed_styles_numbering_gaps_and_malformed_entries() -> None:
    """Flags mixed numeric+author-year styles, numbering gaps, and malformed entries."""
    text = """
    Body
    Our model combines numeric citations [1] with author-year citations (Smith, 2023).

    References
    [1] Smith, J. (2023). Mixed style example paper. Journal of Testing.
    [3] Broken
    """

    result = parse_citations_and_references(text)

    mismatch_codes = {m.code for m in result.format_mismatches}
    assert result.detected_style == "mixed"
    assert "mixed_citation_styles" in mismatch_codes
    assert "numbering_gap" in mismatch_codes
    assert "malformed_reference_entry" in mismatch_codes


def test_detects_missing_references_section_when_citations_exist() -> None:
    """Flags missing References/Bibliography section when in-text citations are present."""
    text = """
    Introduction
    This manuscript cites prior work [1] and (Smith, 2023) without a bibliography section.
    """

    result = parse_citations_and_references(text)

    mismatch_codes = {m.code for m in result.format_mismatches}
    assert "missing_references_section" in mismatch_codes
    assert "[1]" in result.unmatched_in_text_citations
    assert "(Smith, 2023)" in result.unmatched_in_text_citations
