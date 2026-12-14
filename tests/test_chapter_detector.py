"""Tests for chapter detection, content filtering, and filename sanitization."""

from __future__ import annotations

import pymupdf

from book_reader_mcp.chapter_detector import Chapter, detect_chapters
from book_reader_mcp.pdf_utils import sanitize_filename
from book_reader_mcp.server import _is_content_chapter


class TestIsContentChapter:
    """Test real non-content chapter filtering in server.py."""

    def test_regular_chapter_is_content(self) -> None:
        ch = Chapter(index=0, title="Introduction to AI", start_page=0, end_page=10)
        assert _is_content_chapter(ch) is True

    def test_copyright_is_not_content(self) -> None:
        ch = Chapter(index=0, title="Copyright", start_page=0, end_page=1)
        assert _is_content_chapter(ch) is False

    def test_toc_is_not_content(self) -> None:
        ch = Chapter(index=0, title="Table of Contents", start_page=0, end_page=3)
        assert _is_content_chapter(ch) is False

    def test_index_is_not_content(self) -> None:
        ch = Chapter(index=0, title="Index", start_page=0, end_page=5)
        assert _is_content_chapter(ch) is False

    def test_glossary_is_not_content(self) -> None:
        ch = Chapter(index=0, title="Glossary", start_page=0, end_page=3)
        assert _is_content_chapter(ch) is False

    def test_about_author_is_not_content(self) -> None:
        ch = Chapter(index=0, title="About the Author", start_page=0, end_page=1)
        assert _is_content_chapter(ch) is False

    def test_single_page_pdf_is_not_content(self) -> None:
        ch = Chapter(index=0, title="Chapter 1", start_page=5, end_page=5)
        assert _is_content_chapter(ch, book_format="PDF") is False

    def test_single_page_epub_is_content(self) -> None:
        ch = Chapter(index=0, title="Chapter 1", start_page=0, end_page=0)
        assert _is_content_chapter(ch, book_format="EPUB") is True

    def test_acknowledgments_variant(self) -> None:
        ch = Chapter(index=0, title="Acknowledgments", start_page=0, end_page=2)
        assert _is_content_chapter(ch) is False

    def test_acknowledgements_variant(self) -> None:
        ch = Chapter(index=0, title="Acknowledgements", start_page=0, end_page=2)
        assert _is_content_chapter(ch) is False

    def test_case_insensitive(self) -> None:
        ch = Chapter(index=0, title="COPYRIGHT", start_page=0, end_page=2)
        assert _is_content_chapter(ch) is False

    def test_dedication_is_not_content(self) -> None:
        ch = Chapter(index=0, title="Dedication", start_page=0, end_page=0)
        assert _is_content_chapter(ch) is False


class TestSanitizeFilename:
    """Test filename sanitization."""

    def test_basic(self) -> None:
        assert sanitize_filename("Chapter 1") == "chapter_1"

    def test_special_characters(self) -> None:
        result = sanitize_filename("What's Next? (Part 2)")
        assert "?" not in result
        assert "'" not in result
        assert "(" not in result
        assert result == "whats_next_part_2"

    def test_long_title_truncated(self) -> None:
        long_title = "A" * 200
        result = sanitize_filename(long_title)
        assert len(result) <= 80

    def test_whitespace_normalized(self) -> None:
        result = sanitize_filename("  Chapter   One  ")
        assert "  " not in result
        assert result == "chapter_one"

    def test_empty_string_returns_untitled(self) -> None:
        assert sanitize_filename("") == "untitled"

    def test_symbols_only_returns_untitled(self) -> None:
        assert sanitize_filename("!!!???") == "untitled"


class TestChapterDataclass:
    """Test Chapter dataclass."""

    def test_page_count(self) -> None:
        ch = Chapter(index=0, title="Test", start_page=5, end_page=15)
        assert ch.page_count == 11

    def test_single_page_count(self) -> None:
        ch = Chapter(index=0, title="Test", start_page=5, end_page=5)
        assert ch.page_count == 1

    def test_to_dict_is_1_based(self) -> None:
        ch = Chapter(index=0, title="Test", start_page=0, end_page=9)
        d = ch.to_dict()
        assert d["start_page"] == 1
        assert d["end_page"] == 10
        assert d["page_count"] == 10


class TestDetectChapters:
    """Test PDF chapter detection strategies using real PyMuPDF documents."""

    def test_empty_zero_page_pdf_returns_empty_list(self) -> None:
        doc = pymupdf.open()
        try:
            assert detect_chapters(doc) == []
        finally:
            doc.close()

    def test_detect_from_toc_level_1(self) -> None:
        doc = pymupdf.open()
        try:
            for i in range(6):
                page = doc.new_page()
                page.insert_text((72, 72), f"Body text on page {i + 1}")
            doc.set_toc(
                [
                    [1, "Chapter 1: Foundations", 1],
                    [1, "Chapter 2: Practice", 4],
                ]
            )
            chapters = detect_chapters(doc)
            assert len(chapters) == 2
            assert chapters[0].title == "Chapter 1: Foundations"
            assert (chapters[0].start_page, chapters[0].end_page) == (0, 2)
            assert chapters[1].title == "Chapter 2: Practice"
            assert (chapters[1].start_page, chapters[1].end_page) == (3, 5)
        finally:
            doc.close()

    def test_detect_from_toc_level_2_fallback(self) -> None:
        doc = pymupdf.open()
        try:
            for i in range(6):
                page = doc.new_page()
                page.insert_text((72, 72), f"Page {i + 1}")
            doc.set_toc(
                [
                    [1, "Part I", 1],
                    [2, "Section A", 1],
                    [2, "Section B", 4],
                ]
            )
            chapters = detect_chapters(doc)
            assert len(chapters) == 2
            assert chapters[0].start_page == 0
            assert chapters[1].title == "Section B"
            assert chapters[1].start_page == 3
        finally:
            doc.close()

    def test_detect_from_heuristics(self) -> None:
        doc = pymupdf.open()
        try:
            for i in range(6):
                page = doc.new_page()
                if i == 0:
                    page.insert_text(
                        (72, 72), "Chapter 1: Getting Started", fontsize=18
                    )
                elif i == 3:
                    page.insert_text((72, 72), "Chapter 2: Deep Dive", fontsize=18)
                else:
                    page.insert_text((72, 120), f"Regular paragraph on page {i + 1}")
            chapters = detect_chapters(doc)
            assert len(chapters) == 2
            assert chapters[0].title == "Chapter 1: Getting Started"
            assert (chapters[0].start_page, chapters[0].end_page) == (0, 2)
            assert chapters[1].title == "Chapter 2: Deep Dive"
            assert (chapters[1].start_page, chapters[1].end_page) == (3, 5)
        finally:
            doc.close()

    def test_fallback_full_document(self) -> None:
        doc = pymupdf.open()
        try:
            for i in range(3):
                page = doc.new_page()
                page.insert_text((72, 120), f"Plain text page {i + 1}", fontsize=11)
            chapters = detect_chapters(doc)
            assert len(chapters) == 1
            assert chapters[0].title == "Full Document"
            assert (chapters[0].start_page, chapters[0].end_page) == (0, 2)
        finally:
            doc.close()
