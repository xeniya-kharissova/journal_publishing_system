"""Reusable deterministic PDF builders for HTTP API tests."""

import io
import textwrap

from pypdf import PdfWriter


def _escape_pdf_text(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _build_page_stream(text: str, *, wrap_width: int = 92) -> bytes:
    logical_lines: list[str] = []
    for raw_line in text.replace("\r\n", "\n").split("\n"):
        stripped = raw_line.strip()
        if not stripped:
            logical_lines.append("")
            continue
        wrapped = textwrap.wrap(
            stripped,
            width=wrap_width,
            break_long_words=True,
            break_on_hyphens=False,
        )
        logical_lines.extend(wrapped or [""])

    if not logical_lines:
        logical_lines = [""]

    stream_lines = ["BT", "/F1 11 Tf", "50 760 Td", "14 TL"]
    for idx, line in enumerate(logical_lines):
        escaped = _escape_pdf_text(line)
        if idx == 0:
            stream_lines.append(f"({escaped}) Tj")
        else:
            stream_lines.append(f"T* ({escaped}) Tj")
    stream_lines.append("ET")
    return "\n".join(stream_lines).encode("latin-1", errors="replace")


def build_multipage_searchable_pdf(
    pages: list[str],
    *,
    title_metadata: str | None = None,
    author_metadata: str | None = None,
    creator_metadata: str | None = None,
    wrap_width: int = 92,
) -> bytes:
    """Create a valid multi-page searchable PDF preserving logical lines per page."""
    if not pages:
        pages = [""]

    # Object layout:
    # 1: Catalog, 2: Pages, 3: Font
    # For each page i (0-based): page_obj = 4 + 2*i, content_obj = 5 + 2*i
    page_obj_nums = [4 + 2 * i for i in range(len(pages))]
    kids_str = " ".join(f"{num} 0 R" for num in page_obj_nums)

    objects: list[bytes] = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        f"2 0 obj\n<< /Type /Pages /Kids [{kids_str}] /Count {len(pages)} >>\nendobj\n".encode("ascii"),
        b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]

    for i, page_text in enumerate(pages):
        page_num = 4 + 2 * i
        content_num = 5 + 2 * i
        stream_bytes = _build_page_stream(page_text, wrap_width=wrap_width)
        objects.append(
            (
                f"{page_num} 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_num} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{content_num} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

    info_entries: list[str] = []
    if title_metadata is not None:
        info_entries.append(f"/Title ({_escape_pdf_text(title_metadata)})")
    if author_metadata is not None:
        info_entries.append(f"/Author ({_escape_pdf_text(author_metadata)})")
    if creator_metadata is not None:
        info_entries.append(f"/Creator ({_escape_pdf_text(creator_metadata)})")

    info_ref = ""
    if info_entries:
        info_num = len(objects) + 1
        joined = " ".join(info_entries)
        objects.append(
            f"{info_num} 0 obj\n<< {joined} >>\nendobj\n".encode("latin-1", errors="replace")
        )
        info_ref = f" /Info {info_num} 0 R"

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
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R{info_ref} >>\n"
            f"startxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return output.getvalue()


def build_searchable_pdf(
    text: str,
    *,
    title_metadata: str | None = None,
    author_metadata: str | None = None,
    creator_metadata: str | None = None,
    wrap_width: int = 92,
) -> bytes:
    """Create a valid single-page searchable PDF preserving logical lines and optional metadata."""
    return build_multipage_searchable_pdf(
        [text],
        title_metadata=title_metadata,
        author_metadata=author_metadata,
        creator_metadata=creator_metadata,
        wrap_width=wrap_width,
    )


def build_blank_pdf() -> bytes:
    """Create a valid PDF with a single blank page (zero extractable text)."""
    writer = PdfWriter()
    writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def build_sample_manuscript_pdf(title: str = "Sample Scholarly Manuscript") -> bytes:
    """Create a valid searchable PDF with enough text to pass PDF Preflight Validation."""
    body = (
        f"{title}\n\n"
        "Abstract\n"
        "This scholarly manuscript evaluates reproducible software architecture and "
        "automated peer-review workflows across distributed academic publishing platforms.\n\n"
        "Keywords: scholarly publishing, software engineering, peer review\n\n"
        "1. Introduction\n"
        "Modern academic journals require reliable validation and transparent review pipelines."
    )
    return build_searchable_pdf(body, title_metadata=title)
