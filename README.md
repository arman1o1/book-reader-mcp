# book-reader-mcp

[![CI](https://github.com/arman1o1/book-reader-mcp/actions/workflows/ci.yml/badge.svg)](https://github.com/arman1o1/book-reader-mcp/actions/workflows/ci.yml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![MCP](https://img.shields.io/badge/MCP-v2-purple.svg)](https://modelcontextprotocol.io)

MCP server that splits PDF and EPUB books into chapters and serves them to LLMs for summarization. No LLM baked in — your MCP client's model does the thinking.

## Features

- **PDF + EPUB support** — handles both formats with format-aware extraction pipelines and in-memory EPUB chapter caching
- **Auto chapter detection** — parses PDF bookmarks/TOC with heuristic fallback; EPUB uses spine-based extraction with fragment merging
- **Chapter splitting** — saves each PDF chapter as a separate PDF
- **Image extraction** — pulls figures/diagrams (>5KB) from PDFs and injects `[IMAGE]` markers in text
- **Summary PDFs** — renders LLM-generated markdown summaries as formatted PDFs
- **Auto-resume** — detects completed summaries so interrupted workflows continue seamlessly
- **Full-text search** — search across all chapters with context snippets (both PDF and EPUB)
- **Smart filtering** — auto-skips non-content sections (TOC, Copyright, Index, Glossary, etc.)
- **MCP v2 ready** — built on `MCPServer` with `ToolAnnotations` and stdio-safe logging

## Folder Structure

```
project_root/
├── books/                                  # Drop PDF or EPUB books here
│   ├── AI Agents in Action.pdf
│   ├── AI Agents with MCP.epub
│   └── Supply and Demand Trading.pdf
├── books_summarized/                       # Structured output per book
│   └── ai_agents_in_action/
│       ├── chapters/                       # Extracted chapter PDFs
│       │   ├── chapter_01_introduction.pdf
│       │   └── chapter_02_foundations.pdf
│       ├── summaries/                      # LLM-generated summary PDFs
│       │   ├── chapter_01_introduction_summary.pdf
│       │   └── chapter_02_foundations_summary.pdf
│       ├── images/                         # Extracted figures
│       │   ├── ch01_img_01.png
│       │   └── ch02_img_01.png
│       └── 00_complete_book_summary.pdf    # Compiled book summary
└── src/book_reader_mcp/
```

## Installation

### Using uv (recommended)

```bash
git clone https://github.com/arman1o1/book-reader-mcp.git
cd book-reader-mcp
uv sync
```

### Using pip

```bash
git clone https://github.com/arman1o1/book-reader-mcp.git
cd book-reader-mcp
pip install -e .
```

## Configuration

Add to your MCP client's config file:

### Claude Desktop

Edit `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "book-reader": {
      "command": "uv",
      "args": [
        "--directory", "/path/to/book-reader-mcp",
        "run", "book-reader-mcp"
      ]
    }
  }
}
```

### Cursor / Windsurf / Antigravity

Edit your MCP config (`mcp_config.json` or `settings.json`):

```json
{
  "mcpServers": {
    "book-reader": {
      "command": "uv",
      "args": [
        "--directory", "/path/to/book-reader-mcp",
        "run", "book-reader-mcp"
      ]
    }
  }
}
```

### CLI Options

```bash
# Check version
uv run book-reader-mcp --version

# Run over stdio (default), sse, or streamable-http
uv run book-reader-mcp --transport stdio

# Or run as a Python module
uv run python -m book_reader_mcp --transport stdio
```

## Tools

| Tool | Description |
|------|-------------|
| `list_books()` | List available books (PDF/EPUB) in the `books/` folder with index numbers |
| `load_book(pdf_path, output_dir?)` | Load book by index, name, or path. Detects chapters and extracts content |
| `list_chapters()` | List detected chapters with page ranges, image counts, and content flags |
| `get_chapter_text(chapter_index)` | Get full text of a chapter (1-based index) with `[IMAGE]` markers |
| `save_chapter_summary(chapter_index, summary_text)` | Save markdown summary as formatted PDF |
| `get_book_info()` | Get book metadata (title, author, format, pages, file size) |
| `get_summary_status()` | Check which chapters are done — enables auto-resume |
| `search_book(query, max_results?)` | Full-text search with context snippets (PDF + EPUB) |
| `compile_book_summary(summary_text)` | Generate combined book summary PDF |

## Workflow

Tell your LLM:

> "Summarize book 1" or "Summarize the Supply and Demand book"

The LLM will call the tools in sequence:

```
1. list_books()                           -> shows available books
2. load_book("1")                         -> loads by index, detects chapters
3. get_summary_status()                   -> checks for completed summaries
4. get_chapter_text(1)                    -> extracts chapter 1 text
5. [LLM generates summary]
6. save_chapter_summary(1, summary)       -> saves to summaries/ folder
7. ... repeats for each chapter ...
8. compile_book_summary(full_synthesis)   -> saves combined summary
```

### Loading Books

`load_book` accepts multiple input formats:

```
load_book("1")                    -> book index from list_books
load_book("Supply and Demand")    -> partial name match in books/
load_book("mybook.pdf")           -> filename in books/
load_book("mybook.epub")          -> EPUB filename in books/
load_book("C:/full/path.pdf")     -> absolute path (PDF)
load_book("C:/full/path.epub")    -> absolute path (EPUB)
```

## Chapter Detection

### PDF (three-tier approach)

1. **TOC/Bookmarks** (primary) — Parses embedded table of contents level-1 entries, falling back to level-2 if too few exist.
2. **Heuristic detection** (fallback) — Scans for patterns like "Chapter X", "Part X", numbered headings ("1. Introduction"), and large-font text (≥16pt) in the top 40% of pages.
3. **Whole document** (last resort) — Treats the entire PDF as a single chapter (0-page PDFs return an empty chapter list).

### EPUB (spine-based extraction)

1. **Spine parsing** — Reads the EPUB's spine once during `load_book` and extracts titles and text in a single BeautifulSoup pass per XHTML item.
2. **Fragment merging** — Short fragments (< 1500 chars) are merged with adjacent sections to prevent over-fragmentation.
3. **Session caching** — Parsed chapter text is cached in memory for instant `get_chapter_text` and `search_book` calls.

> **Note:** EPUB page counts are estimates (~1 page per 1500 characters).

## Dependencies

| Package | Purpose |
|---------|---------|
| `mcp[cli]` | MCP v2 server framework (`MCPServer` & `ToolAnnotations`) |
| `pymupdf` | PDF parsing, text extraction, chapter splitting |
| `ebooklib` | EPUB parsing and spine traversal |
| `beautifulsoup4` | HTML/XHTML content extraction from EPUB fragments |
| `markdown` + `xhtml2pdf` | Markdown-to-PDF summary rendering |

## Development

```bash
# Install with dev dependencies
uv sync --extra dev

# Lint and format check
uv run ruff check .
uv run ruff format --check .

# Type check
uv run mypy src tests

# Run tests with coverage
uv run pytest --cov=book_reader_mcp --cov-report=term-missing
```

## License

[MIT](LICENSE)
