"""
book-reader-mcp: MCP server for chapter-wise PDF and EPUB book reading.

Splits books into chapters, extracts text for LLM summarization,
and saves summaries as formatted PDFs. No LLM baked in — your MCP
client's model does the thinking.

Folder convention:
    books/              — Drop PDF/EPUB books here
    books_summarized/   — Structured output per book

Tools:
    list_books           — List available books in books/ folder
    load_book            — Load a book, detect chapters, prepare for processing
    list_chapters        — List detected chapters with metadata
    get_chapter_text     — Get full text of one chapter (1-based index)
    save_chapter_summary — Save an LLM-generated summary as a formatted PDF
    get_book_info        — Get book metadata (title, author, format)
    get_summary_status   — Check which chapters have been summarized (auto-resume)
    search_book          — Full-text search across all chapters
    compile_book_summary — Generate a combined book summary PDF
"""

from __future__ import annotations

import argparse
import contextlib
import json
import logging
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import pymupdf
from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations

from . import __version__
from .chapter_detector import Chapter, detect_chapters
from .epub_utils import (
    extract_epub_images,
    extract_epub_text,
    load_epub,
    search_epub,
)
from .pdf_utils import (
    create_compiled_summary_pdf,
    create_summary_pdf,
    sanitize_filename,
    split_chapter_to_pdf,
)
from .pdf_utils import (
    extract_chapter_images as extract_pdf_images,
)
from .pdf_utils import (
    extract_chapter_text as extract_pdf_text,
)
from .pdf_utils import (
    get_book_metadata as get_pdf_metadata,
)

# Configure stdio-safe logging (always stderr, never stdout)
logger = logging.getLogger("book-reader-mcp")
if not logger.handlers:
    _stderr_handler = logging.StreamHandler(sys.stderr)
    _stderr_handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logger.addHandler(_stderr_handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

# ---------------------------------------------------------------------------
# Non-content chapter detection
# ---------------------------------------------------------------------------
_NON_CONTENT_PATTERNS = re.compile(
    r"^(copyright|table of contents|index|glossary|about the author|dedication|"
    r"acknowledg(?:e?ments?)|colophon|title page|half title|cover|also by|other books|"
    r"front matter|back matter|contents|list of figures|list of tables|"
    r"permissions|credits|praise for)\b",
    re.IGNORECASE,
)


def _is_content_chapter(chapter: Chapter, book_format: str = "PDF") -> bool:
    """Determine if a chapter is actual content vs structural section."""
    title = chapter.title.strip()
    if _NON_CONTENT_PATTERNS.match(title):
        return False

    # For EPUB, trust the smart merge/filter logic in epub_utils
    if book_format.upper() == "EPUB":
        return True

    return chapter.page_count >= 2


# ---------------------------------------------------------------------------
# Runtime project directory helpers
# ---------------------------------------------------------------------------
def _get_books_dir() -> Path:
    """Return the active books/ directory relative to current working directory."""
    return Path.cwd() / "books"


def _get_summaries_dir() -> Path:
    """Return the active books_summarized/ directory relative to current cwd."""
    return Path.cwd() / "books_summarized"


# ---------------------------------------------------------------------------
# Typed session state
# ---------------------------------------------------------------------------
@dataclass
class BookSession:
    """In-memory state for the currently loaded book."""

    doc: pymupdf.Document | None = None
    chapters: list[Chapter] = field(default_factory=list)
    epub_chapter_texts: list[str] = field(default_factory=list)
    book_dir: Path | None = None
    chapters_dir: Path | None = None
    summaries_dir: Path | None = None
    book_title: str = ""
    book_path: Path | None = None
    book_format: Literal["PDF", "EPUB"] = "PDF"
    metadata: dict[str, Any] = field(default_factory=dict)
    chapter_images: dict[int, list[dict[str, Any]]] = field(default_factory=dict)

    @property
    def is_loaded(self) -> bool:
        if self.book_path is None:
            return False
        if self.book_format == "PDF":
            return self.doc is not None
        return True

    def close(self) -> None:
        """Close any open PyMuPDF document and reset session fields."""
        if self.doc is not None:
            with contextlib.suppress(Exception):
                self.doc.close()
            logger.info("Closed previously loaded book")
        self.doc = None
        self.chapters = []
        self.epub_chapter_texts = []
        self.book_dir = None
        self.chapters_dir = None
        self.summaries_dir = None
        self.book_title = ""
        self.book_path = None
        self.book_format = "PDF"
        self.metadata = {}
        self.chapter_images = {}


_session = BookSession()


def _ensure_book_loaded() -> BookSession:
    """Return the active BookSession or raise if no book is loaded."""
    if not _session.is_loaded:
        raise ValueError("No book loaded. Call load_book first.")
    return _session


# ---------------------------------------------------------------------------
# MCP server instance
# ---------------------------------------------------------------------------
mcp = MCPServer(
    "book-reader",
    instructions=(
        "Book reader that splits PDF and EPUB books into chapters for summarization. "
        "Workflow: 1) list_books -> 2) load_book -> 3) list_chapters -> "
        "4) get_chapter_text for each chapter -> 5) summarize with your LLM -> "
        "6) save_chapter_summary for each. Process ONE chapter at a time to "
        "avoid blowing context."
    ),
)

_READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)

_WRITE_IDEMPOTENT_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _resolve_book_path(path_str: str) -> Path:
    """Resolve a book path from index, name, or absolute path."""
    stripped = path_str.strip()
    if not stripped:
        raise ValueError("Book path cannot be empty.")

    books_dir = _get_books_dir()
    books_dir.mkdir(exist_ok=True)

    supported_files = sorted(
        list(books_dir.glob("*.pdf")) + list(books_dir.glob("*.epub"))
    )

    # 1. Numeric index
    if stripped.isdigit():
        idx = int(stripped) - 1
        if idx < 0 or idx >= len(supported_files):
            raise ValueError(
                f"Book index {stripped} out of range. "
                f"Available: 1-{len(supported_files)}. Use list_books to see options."
            )
        return supported_files[idx]

    path = Path(stripped)

    # 2. If not absolute, look in books/
    if not path.is_absolute():
        candidate = books_dir / stripped
        if candidate.exists():
            return candidate

        for ext in (".pdf", ".epub"):
            if not stripped.lower().endswith(ext):
                candidate = books_dir / (stripped + ext)
                if candidate.exists():
                    return candidate

        for p in supported_files:
            if stripped.lower() in p.stem.lower():
                return p

        raise FileNotFoundError(
            f"No book matching '{stripped}' found in {books_dir}. "
            "Use list_books to see available books."
        )

    # 3. Absolute path — use directly
    if not path.exists():
        raise FileNotFoundError(f"Book not found: {path_str}")
    return path


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def list_books() -> str:
    """List available PDF and EPUB books in the books/ folder."""
    books_dir = _get_books_dir()
    books_dir.mkdir(exist_ok=True)
    supported_files = sorted(
        list(books_dir.glob("*.pdf")) + list(books_dir.glob("*.epub"))
    )
    books: list[dict[str, Any]] = []
    for i, p in enumerate(supported_files, 1):
        size_mb = round(p.stat().st_size / (1024 * 1024), 2)
        books.append(
            {
                "index": i,
                "name": p.stem,
                "file": p.name,
                "format": p.suffix.lstrip(".").upper(),
                "size_mb": size_mb,
            }
        )

    return json.dumps(
        {
            "books_dir": str(books_dir),
            "count": len(books),
            "books": books,
        },
        indent=2,
    )


@mcp.tool(annotations=_WRITE_IDEMPOTENT_ANNOTATIONS)
def load_book(pdf_path: str, output_dir: str = "") -> str:
    """Load a PDF or EPUB book, detect chapters, and prepare for summarization."""
    path = _resolve_book_path(pdf_path)
    file_format = path.suffix.lower().lstrip(".")
    if file_format not in {"pdf", "epub"}:
        raise ValueError(f"Unsupported file format: {file_format}")

    _session.close()

    doc: pymupdf.Document | None = None
    epub_book = None
    epub_chapter_texts: list[str] = []

    if file_format == "pdf":
        doc = pymupdf.open(str(path))
        metadata = get_pdf_metadata(doc, path)
        chapters = detect_chapters(doc)
        fmt: Literal["PDF", "EPUB"] = "PDF"
    else:
        epub_book, metadata, chapters, epub_chapter_texts = load_epub(path)
        fmt = "EPUB"

    book_title = str(metadata["title"])
    logger.info("Loaded '%s' (%s format)", book_title, fmt)

    if output_dir:
        book_dir = Path(output_dir)
    else:
        summaries_root = _get_summaries_dir()
        summaries_root.mkdir(parents=True, exist_ok=True)
        book_dir = summaries_root / sanitize_filename(book_title)

    book_dir.mkdir(parents=True, exist_ok=True)

    chapters_dir = book_dir / "chapters"
    summaries_dir = book_dir / "summaries"
    images_dir = book_dir / "images"
    chapters_dir.mkdir(exist_ok=True)
    summaries_dir.mkdir(exist_ok=True)
    images_dir.mkdir(exist_ok=True)

    chapter_pdfs: list[str] = []
    chapter_images: dict[int, list[dict[str, Any]]] = {}

    if fmt == "PDF" and doc is not None:
        for ch in chapters:
            safe_title = sanitize_filename(ch.title)
            filename = f"chapter_{ch.index + 1:02d}_{safe_title}.pdf"
            ch_path = chapters_dir / filename
            split_chapter_to_pdf(doc, ch, ch_path)
            chapter_pdfs.append(str(ch_path))
            ch_prefix = f"ch{ch.index + 1:02d}"
            images = extract_pdf_images(doc, ch, book_dir, ch_prefix)
            chapter_images[ch.index] = images
    else:
        extract_epub_images(path, 0, book_dir, book=epub_book)
        for ch in chapters:
            chapter_images[ch.index] = []

    _session.doc = doc
    _session.chapters = chapters
    _session.epub_chapter_texts = epub_chapter_texts
    _session.book_dir = book_dir
    _session.chapters_dir = chapters_dir
    _session.summaries_dir = summaries_dir
    _session.book_title = book_title
    _session.book_path = path
    _session.book_format = fmt
    _session.metadata = metadata
    _session.chapter_images = chapter_images

    chapters_info: list[dict[str, Any]] = []
    for ch in chapters:
        info = ch.to_dict()
        info["images_count"] = len(chapter_images.get(ch.index, []))
        info["is_content"] = _is_content_chapter(ch, book_format=fmt)
        chapters_info.append(info)

    result: dict[str, Any] = {
        "status": "loaded",
        "format": fmt,
        "metadata": metadata,
        "output_directory": str(book_dir),
        "summaries_directory": str(summaries_dir),
        "chapters_detected": len(chapters),
        "chapters": chapters_info,
    }
    if chapter_pdfs:
        result["chapter_pdfs"] = chapter_pdfs

    return json.dumps(result, indent=2)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def list_chapters() -> str:
    """List all detected chapters in the currently loaded book."""
    session = _ensure_book_loaded()

    chapters_info: list[dict[str, Any]] = []
    for ch in session.chapters:
        info = ch.to_dict()
        info["images_count"] = len(session.chapter_images.get(ch.index, []))
        info["is_content"] = _is_content_chapter(ch, book_format=session.book_format)
        chapters_info.append(info)

    return json.dumps(
        {
            "book_title": session.book_title,
            "format": session.book_format,
            "chapters": chapters_info,
        },
        indent=2,
    )


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def get_chapter_text(chapter_index: int) -> str:
    """Get the full text content of a specific chapter (1-based index)."""
    session = _ensure_book_loaded()

    idx = chapter_index - 1
    chapters = session.chapters
    if idx < 0 or idx >= len(chapters):
        raise ValueError(
            f"Invalid chapter index {chapter_index}. Valid: 1-{len(chapters)}"
        )

    chapter = chapters[idx]
    images_info = session.chapter_images.get(idx, [])

    if session.book_format == "PDF":
        assert session.doc is not None
        text = extract_pdf_text(session.doc, chapter, images_info)
        header = (
            f"=== {session.book_title} ===\n"
            f"=== Chapter {chapter_index}: {chapter.title} ===\n"
            f"=== Pages {chapter.start_page + 1}-{chapter.end_page + 1} "
            f"({chapter.page_count} pages) ===\n"
        )
    else:
        assert session.book_path is not None
        text = extract_epub_text(
            session.book_path,
            idx,
            chapters,
            cached_texts=session.epub_chapter_texts,
        )
        header = (
            f"=== {session.book_title} ===\n"
            f"=== Chapter {chapter_index}: {chapter.title} ===\n"
            f"=== ~{chapter.page_count} estimated pages ===\n"
        )

    if images_info:
        header += f"=== {len(images_info)} images extracted ===\n"

    return header + "\n" + text


@mcp.tool(annotations=_WRITE_IDEMPOTENT_ANNOTATIONS)
def save_chapter_summary(chapter_index: int, summary_text: str) -> str:
    """Save a chapter summary as a formatted PDF file."""
    session = _ensure_book_loaded()
    if not summary_text or not summary_text.strip():
        raise ValueError("summary_text cannot be empty.")

    idx = chapter_index - 1
    chapters = session.chapters
    if idx < 0 or idx >= len(chapters):
        raise ValueError(
            f"Invalid chapter index {chapter_index}. Valid: 1-{len(chapters)}"
        )

    assert session.summaries_dir is not None
    chapter = chapters[idx]
    safe_title = sanitize_filename(chapter.title)
    filename = f"chapter_{chapter_index:02d}_{safe_title}_summary.pdf"
    output_path = session.summaries_dir / filename

    create_summary_pdf(
        summary_text=summary_text,
        chapter_title=chapter.title,
        book_title=session.book_title,
        output_path=output_path,
    )
    return json.dumps(
        {
            "status": "saved",
            "chapter_index": chapter_index,
            "summary_pdf": str(output_path),
        },
        indent=2,
    )


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def get_book_info() -> str:
    """Get metadata about the currently loaded book."""
    session = _ensure_book_loaded()
    metadata = dict(session.metadata)
    metadata["format"] = session.book_format
    metadata["output_directory"] = str(session.book_dir)
    metadata["chapters_detected"] = len(session.chapters)
    return json.dumps(metadata, indent=2)


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def get_summary_status() -> str:
    """Check which chapters have already been summarized."""
    session = _ensure_book_loaded()
    assert session.summaries_dir is not None
    summaries_dir = session.summaries_dir

    statuses: list[dict[str, Any]] = []
    for ch in session.chapters:
        ch_index = ch.index + 1
        safe_title = sanitize_filename(ch.title)
        summary_name = f"chapter_{ch_index:02d}_{safe_title}_summary.pdf"
        expected = summaries_dir / summary_name
        is_done = expected.exists()
        statuses.append(
            {
                "chapter_index": ch_index,
                "title": ch.title,
                "is_content": _is_content_chapter(ch, book_format=session.book_format),
                "status": "completed" if is_done else "pending",
            }
        )

    content_chapters = [s for s in statuses if s["is_content"]]
    content_completed = sum(1 for s in content_chapters if s["status"] == "completed")
    return json.dumps(
        {
            "total_chapters": len(session.chapters),
            "content_chapters": len(content_chapters),
            "completed": content_completed,
            "progress_pct": round(
                100 * content_completed / max(len(content_chapters), 1), 1
            ),
            "chapters": statuses,
        },
        indent=2,
    )


@mcp.tool(annotations=_READ_ONLY_ANNOTATIONS)
def search_book(query: str, max_results: int = 20) -> str:
    """
    Search across all chapters in the loaded book for a text query.

    Returns matching passages with chapter index, page number, and
    surrounding context. Case-insensitive.

    Args:
        query: The text to search for (must be non-empty).
        max_results: Maximum number of matches to return (default 20, must be >= 1).

    Returns:
        JSON with query, match count, and array of matches with context.
    """
    session = _ensure_book_loaded()
    if not query or not query.strip():
        raise ValueError("Search query cannot be empty.")
    if max_results < 1:
        raise ValueError("max_results must be at least 1.")

    chapters = session.chapters
    query_lower = query.lower()
    matches: list[dict[str, Any]] = []

    if session.book_format == "EPUB":
        assert session.book_path is not None
        matches = search_epub(
            session.book_path,
            query,
            chapters,
            max_results,
            cached_texts=session.epub_chapter_texts,
        )
    else:
        assert session.doc is not None
        doc = session.doc
        for ch in chapters:
            for page_num in range(ch.start_page, ch.end_page + 1):
                page = doc[page_num]
                text = str(page.get_text("text"))
                text_lower = text.lower()
                idx = text_lower.find(query_lower)
                if idx != -1:
                    start = max(0, idx - 100)
                    end = min(len(text), idx + len(query) + 100)
                    snippet = text[start:end].strip()
                    if start > 0:
                        snippet = "..." + snippet
                    if end < len(text):
                        snippet = snippet + "..."
                    matches.append(
                        {
                            "chapter_index": ch.index + 1,
                            "chapter_title": ch.title,
                            "page": page_num + 1,
                            "snippet": snippet,
                        }
                    )
                    if len(matches) >= max_results:
                        break
            if len(matches) >= max_results:
                break

    logger.info("Search '%s': %d matches found", query, len(matches))

    return json.dumps(
        {
            "query": query,
            "total_matches": len(matches),
            "matches": matches,
        },
        indent=2,
    )


@mcp.tool(annotations=_WRITE_IDEMPOTENT_ANNOTATIONS)
def compile_book_summary(summary_text: str) -> str:
    """Generate a compiled full-book summary PDF."""
    session = _ensure_book_loaded()
    if not summary_text or not summary_text.strip():
        raise ValueError("summary_text cannot be empty.")

    assert session.book_dir is not None
    output_path = session.book_dir / "00_complete_book_summary.pdf"
    create_compiled_summary_pdf(summary_text, session.book_title, output_path)
    return json.dumps(
        {"status": "saved", "summary_pdf": str(output_path)},
        indent=2,
    )


@mcp.prompt()
def summarize_book(pdf_path: str) -> str:
    """Instructions for summarizing a book."""
    return f"You are summarizing a book. Start by calling load_book('{pdf_path}')."


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="book-reader-mcp",
        description="MCP server for chapter-wise PDF and EPUB book reading.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {__version__}",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol to use (default: stdio).",
    )
    return parser


def main(argv: list[str] | None = None) -> None:
    """Run the book-reader MCP server."""
    args = _build_arg_parser().parse_args(argv)
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
