"""Tests for pdf_utils and epub_utils using synthetic PDF and EPUB fixtures."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pymupdf
from ebooklib import epub

from book_reader_mcp.chapter_detector import Chapter
from book_reader_mcp.epub_utils import (
    extract_epub_chapters,
    extract_epub_images,
    extract_epub_text,
    get_epub_metadata,
    load_epub,
    search_epub,
)
from book_reader_mcp.pdf_utils import (
    create_compiled_summary_pdf,
    create_summary_pdf,
    extract_chapter_text,
    get_book_metadata,
    split_chapter_to_pdf,
)


def _make_sample_pdf(path: Path) -> Path:
    doc = pymupdf.open()
    try:
        doc.set_metadata({"title": "Sample PDF Book", "author": "Jane Doe"})
        for i in range(4):
            page = doc.new_page()
            page.insert_text(
                (72, 72),
                f"Page {i + 1} discusses quantum entanglement and systems.",
            )
        doc.set_toc(
            [
                [1, "Chapter 1: Intro", 1],
                [1, "Chapter 2: Details", 3],
            ]
        )
        doc.save(str(path))
    finally:
        doc.close()
    return path


def _make_sample_epub(path: Path) -> Path:
    book = epub.EpubBook()
    book.set_identifier("test-book-001")
    book.set_title("Sample EPUB Book")
    book.set_language("en")
    book.add_author("John Smith")

    long_body_1 = "Alpha systems and distributed consensus. " * 60
    long_body_2 = "Beta architectures and fault tolerance. " * 60

    c1 = epub.EpubHtml(title="Chapter One", file_name="chap_01.xhtml", lang="en")
    c1.content = (
        f"<html><head><title>Ch1</title></head>"
        f"<body><h1>Chapter One</h1><style>p{{color:red}}</style>"
        f"<p>{long_body_1}</p></body></html>"
    )

    short_note = epub.EpubHtml(title="Short Note", file_name="note.xhtml", lang="en")
    short_note.content = (
        "<html><body><p>A brief interlude merged into chapter one.</p></body></html>"
    )

    c2 = epub.EpubHtml(title="Chapter Two", file_name="chap_02.xhtml", lang="en")
    c2.content = f"<html><body><h1>Chapter Two</h1><p>{long_body_2}</p></body></html>"

    img = epub.EpubItem(
        uid="img1",
        file_name="images/diagram.png",
        media_type="image/png",
        content=b"\x89PNG\r\n\x1a\nfake-png-bytes",
    )

    for item in (c1, short_note, c2, img):
        book.add_item(item)

    book.toc = (c1, c2)
    book.add_item(epub.EpubNcx())
    book.add_item(epub.EpubNav())
    book.spine = [c1, short_note, c2]
    epub.write_epub(str(path), book)
    return path


class TestPdfUtils:
    """Test PDF splitting, text extraction, metadata, and summary PDF generation."""

    def test_metadata_split_and_text(self, tmp_path: Path) -> None:
        pdf_path = _make_sample_pdf(tmp_path / "sample.pdf")
        doc = pymupdf.open(str(pdf_path))
        try:
            meta = get_book_metadata(doc, pdf_path)
            assert meta["title"] == "Sample PDF Book"
            assert meta["author"] == "Jane Doe"
            assert meta["total_pages"] == 4

            ch1 = Chapter(index=0, title="Chapter 1: Intro", start_page=0, end_page=1)
            out_pdf = split_chapter_to_pdf(doc, ch1, tmp_path / "ch1.pdf")
            assert out_pdf.exists()
            split_doc = pymupdf.open(str(out_pdf))
            try:
                assert len(split_doc) == 2
            finally:
                split_doc.close()

            images_info = [
                {
                    "page": 1,
                    "width": 640,
                    "height": 480,
                    "path": str(tmp_path / "img.png"),
                }
            ]
            text = extract_chapter_text(doc, ch1, images_info=images_info)
            assert "--- Page 1 ---" in text
            assert "[IMAGE on page 1: 640x480px" in text
            assert "quantum entanglement" in text
        finally:
            doc.close()

    def test_summary_pdf_generation(self, tmp_path: Path) -> None:
        ch_pdf = create_summary_pdf(
            summary_text="# Key Points\n\n- Point **one**\n- Point *two*",
            chapter_title="Chapter 1 & Intro",
            book_title="Sample <Book>",
            output_path=tmp_path / "summary.pdf",
        )
        assert ch_pdf.exists()
        assert ch_pdf.stat().st_size > 0

        compiled_pdf = create_compiled_summary_pdf(
            summary_text="## Overview\n\nFull book synthesis.",
            book_title="Sample Book",
            output_path=tmp_path / "compiled.pdf",
        )
        assert compiled_pdf.exists()
        assert compiled_pdf.stat().st_size > 0


class TestEpubUtils:
    """Test EPUB loading, merging, caching, images, and search."""

    def test_load_epub_merges_short_fragments_and_strips_styles(
        self, tmp_path: Path
    ) -> None:
        epub_path = _make_sample_epub(tmp_path / "sample.epub")
        book, meta, chapters, texts = load_epub(epub_path)

        assert meta["title"] == "Sample EPUB Book"
        assert meta["author"] == "John Smith"
        assert len(chapters) == 2
        assert chapters[0].title == "Chapter One"
        assert chapters[1].title == "Chapter Two"
        assert "distributed consensus" in texts[0]
        assert "brief interlude merged into chapter one" in texts[0]
        assert "color:red" not in texts[0]

        images = extract_epub_images(epub_path, 0, tmp_path, book=book)
        assert len(images) == 1
        assert Path(images[0]["path"]).exists()

    def test_cached_text_and_search_avoid_disk_reread(self, tmp_path: Path) -> None:
        epub_path = _make_sample_epub(tmp_path / "sample.epub")
        _, _, chapters, cached_texts = load_epub(epub_path)

        with patch("book_reader_mcp.epub_utils._read_epub") as mock_read:
            text = extract_epub_text(epub_path, 1, chapters, cached_texts=cached_texts)
            matches = search_epub(
                epub_path,
                "fault tolerance",
                chapters,
                max_results=5,
                cached_texts=cached_texts,
            )
            mock_read.assert_not_called()

        assert "fault tolerance" in text
        assert len(matches) == 1
        assert matches[0]["chapter_index"] == 2
        assert matches[0]["chapter_title"] == "Chapter Two"

    def test_direct_epub_helpers_remain_compatible(self, tmp_path: Path) -> None:
        epub_path = _make_sample_epub(tmp_path / "sample.epub")
        meta = get_epub_metadata(epub_path)
        assert meta["title"] == "Sample EPUB Book"
        chapters = extract_epub_chapters(epub_path)
        assert len(chapters) == 2
        text = extract_epub_text(epub_path, 0, chapters)
        assert "distributed consensus" in text
        assert extract_epub_text(epub_path, 99, chapters) == ""
