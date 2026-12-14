"""End-to-end tests for the book-reader MCP server tools and CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest
from mcp.server.mcpserver import MCPServer

from book_reader_mcp import __version__, server
from tests.test_book_utils import _make_sample_epub, _make_sample_pdf


@pytest.fixture(autouse=True)
def _reset_session():
    """Ensure every test starts and ends with a clean BookSession."""
    server._session.close()
    yield
    server._session.close()


class TestMcpRegistration:
    """Verify MCPServer v2 tool/prompt registration and ToolAnnotations."""

    def test_server_instance_and_tools_registered(self) -> None:
        assert isinstance(server.mcp, MCPServer)
        tools = asyncio.run(server.mcp.list_tools())
        tool_map = {t.name: t for t in tools}

        expected_tools = {
            "list_books",
            "load_book",
            "list_chapters",
            "get_chapter_text",
            "save_chapter_summary",
            "get_book_info",
            "get_summary_status",
            "search_book",
            "compile_book_summary",
        }
        assert expected_tools.issubset(tool_map.keys())

        read_only_tools = {
            "list_books",
            "list_chapters",
            "get_chapter_text",
            "get_book_info",
            "get_summary_status",
            "search_book",
        }
        for name in expected_tools:
            ann = tool_map[name].annotations
            assert ann is not None
            assert ann.destructive_hint is False
            assert ann.idempotent_hint is True
            assert ann.open_world_hint is False
            assert ann.read_only_hint is (name in read_only_tools)

    def test_prompt_registered(self) -> None:
        prompts = asyncio.run(server.mcp.list_prompts())
        prompt_names = {p.name for p in prompts}
        assert "summarize_book" in prompt_names
        assert "load_book('demo.pdf')" in server.summarize_book("demo.pdf")


class TestPdfWorkflow:
    """Test end-to-end PDF book tools with runtime CWD resolution."""

    def test_full_pdf_workflow(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        books_dir = tmp_path / "books"
        books_dir.mkdir()
        _make_sample_pdf(books_dir / "quantum_guide.pdf")

        listed = json.loads(server.list_books())
        assert listed["count"] == 1
        assert listed["books"][0]["format"] == "PDF"

        loaded = json.loads(server.load_book("1"))
        assert loaded["status"] == "loaded"
        assert loaded["format"] == "PDF"
        assert loaded["chapters_detected"] == 2
        assert len(loaded["chapter_pdfs"]) == 2

        chapters = json.loads(server.list_chapters())
        assert len(chapters["chapters"]) == 2

        info = json.loads(server.get_book_info())
        assert info["title"] == "Sample PDF Book"
        assert info["format"] == "PDF"
        assert info["chapters_detected"] == 2

        ch1_text = server.get_chapter_text(1)
        assert "Chapter 1: Intro" in ch1_text
        assert "quantum entanglement" in ch1_text

        search_res = json.loads(server.search_book("quantum", max_results=2))
        assert search_res["total_matches"] == 2

        save_res = json.loads(
            server.save_chapter_summary(1, "## Summary\n\nChapter 1 key takeaways.")
        )
        assert save_res["status"] == "saved"
        assert Path(save_res["summary_pdf"]).exists()

        status = json.loads(server.get_summary_status())
        assert status["content_chapters"] == 2
        assert status["completed"] == 1
        assert status["progress_pct"] == 50.0

        compiled = json.loads(
            server.compile_book_summary("# Complete Summary\n\nAll chapters.")
        )
        assert compiled["status"] == "saved"
        assert Path(compiled["summary_pdf"]).exists()


class TestEpubWorkflow:
    """Test end-to-end EPUB workflow and verify chapter text caching."""

    def test_epub_load_text_and_search_use_cache(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        books_dir = tmp_path / "books"
        books_dir.mkdir()
        _make_sample_epub(books_dir / "systems.epub")

        loaded = json.loads(server.load_book("systems"))
        assert loaded["format"] == "EPUB"
        assert loaded["chapters_detected"] == 2

        with patch("book_reader_mcp.epub_utils._read_epub") as mock_read:
            text = server.get_chapter_text(2)
            search_res = json.loads(server.search_book("distributed consensus"))
            info = json.loads(server.get_book_info())
            mock_read.assert_not_called()

        assert "Chapter Two" in text
        assert "fault tolerance" in text
        assert search_res["total_matches"] == 1
        assert info["format"] == "EPUB"


class TestValidationAndErrors:
    """Test error handling and input validation."""

    def test_tools_require_loaded_book(self) -> None:
        with pytest.raises(ValueError, match="No book loaded"):
            server.list_chapters()
        with pytest.raises(ValueError, match="No book loaded"):
            server.get_book_info()
        with pytest.raises(ValueError, match="No book loaded"):
            server.search_book("test")

    def test_search_and_summary_validation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(tmp_path)
        pdf_path = _make_sample_pdf(tmp_path / "book.pdf")
        server.load_book(str(pdf_path), output_dir=str(tmp_path / "out"))

        with pytest.raises(ValueError, match="Search query cannot be empty"):
            server.search_book("   ")
        with pytest.raises(ValueError, match="max_results must be at least 1"):
            server.search_book("quantum", max_results=0)
        with pytest.raises(ValueError, match="summary_text cannot be empty"):
            server.save_chapter_summary(1, "   ")
        with pytest.raises(ValueError, match="summary_text cannot be empty"):
            server.compile_book_summary("")
        with pytest.raises(ValueError, match="Invalid chapter index"):
            server.get_chapter_text(99)

    def test_unsupported_format_and_missing_file(self, tmp_path: Path) -> None:
        txt_file = tmp_path / "notes.txt"
        txt_file.write_text("hello", encoding="utf-8")
        with pytest.raises(ValueError, match="Unsupported file format"):
            server.load_book(str(txt_file))
        with pytest.raises(FileNotFoundError):
            server.load_book(str(tmp_path / "missing.pdf"))

    def test_cli_arg_parser(self, capsys: pytest.CaptureFixture[str]) -> None:
        parser = server._build_arg_parser()
        args = parser.parse_args(["--transport", "sse"])
        assert args.transport == "sse"

        with pytest.raises(SystemExit) as exc:
            parser.parse_args(["--version"])
        assert exc.value.code == 0
        captured = capsys.readouterr()
        assert __version__ in captured.out
