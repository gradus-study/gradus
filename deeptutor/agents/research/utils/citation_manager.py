#!/usr/bin/env python
# Modified by the Gradus project, 2026.
"""
CitationManager - Citation management system
Responsible for extracting citation information from tool calls and managing citation JSON files
"""

import asyncio
from datetime import datetime
import html
import json
from pathlib import Path
from typing import Any

from deeptutor.services.path_service import get_path_service
from deeptutor.utils.json_parser import parse_json_response

_RAG_SOURCE_FIELDS = ("chunks", "documents", "sources", "context", "retrieved_docs")


def _as_text(value: Any) -> str:
    """Normalize optional source metadata without leaking ``None`` values."""
    if value is None:
        return ""
    return value if isinstance(value, str) else str(value)


def _rag_source_payload(answer_data: Any) -> tuple[list[Any], str]:
    """Normalize the object- and list-shaped payloads returned by RAG tools."""
    if isinstance(answer_data, list):
        return answer_data, ""
    if not isinstance(answer_data, dict):
        return [], ""

    kb_name = _as_text(answer_data.get("kb_name"))
    for field_name in _RAG_SOURCE_FIELDS:
        value = answer_data.get(field_name)
        if isinstance(value, list):
            return value, kb_name
    return [], kb_name


def _rag_source_info(document: Any, index: int) -> dict[str, Any]:
    """Convert one heterogeneous RAG result into stable citation metadata."""
    if isinstance(document, str):
        return {"content_preview": document[:200]}
    if not isinstance(document, dict):
        return {}

    content = document.get("content", document.get("text", ""))
    return {
        "title": _as_text(document.get("title", document.get("doc_title", ""))),
        "content_preview": _as_text(content)[:200],
        "source_file": _as_text(
            document.get("source", document.get("file_path", document.get("filename", "")))
        ),
        "page": document.get("page", document.get("page_number", "")),
        "chunk_id": document.get("chunk_id", document.get("id", index)),
        "score": document.get("score", document.get("similarity", "")),
    }


class CitationManager:
    """Citation manager with global ID management"""

    def __init__(self, research_id: str, cache_dir: Path | None = None):
        """
        Initialize citation manager

        Args:
            research_id: Research task ID
            cache_dir: Cache directory path, if None uses default path
        """
        self.research_id = research_id
        if cache_dir is None:
            cache_dir = get_path_service().get_task_workspace("deep_research", research_id)
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        self.citations_file = self.cache_dir / "citations.json"
        self._citations: dict[str, dict[str, Any]] = {}

        # Global citation ID counters
        self._plan_counter = 0  # For PLAN-XX format (planning stage)
        self._block_counters: dict[str, int] = {}  # For CIT-X-XX format (research stage)

        # Lock for thread-safe operations in parallel mode
        self._lock = asyncio.Lock()

        self._load_citations()

    def generate_research_citation_id(self, block_id: str) -> str:
        """
        Generate a new citation ID for research stage (CIT-X-XX format)

        Args:
            block_id: Block ID (e.g., "block_3")

        Returns:
            Citation ID in CIT-X-XX format
        """
        # Extract block number from block_id
        block_num = 0
        try:
            if block_id and "_" in block_id:
                block_num = int(block_id.split("_")[1])
        except (ValueError, IndexError):
            block_num = 0

        # Increment counter for this block
        block_key = str(block_num)
        if block_key not in self._block_counters:
            self._block_counters[block_key] = 0
        self._block_counters[block_key] += 1

        return f"CIT-{block_num}-{self._block_counters[block_key]:02d}"

    def _load_citations(self):
        """Load citation information from JSON file and restore counters"""
        if self.citations_file.exists():
            try:
                with open(self.citations_file, encoding="utf-8") as f:
                    data = json.load(f)
                    self._citations = data.get("citations", {})

                    # Try to restore counters from saved state first
                    counters = data.get("counters", {})
                    if counters:
                        self._plan_counter = counters.get("plan_counter", 0)
                        self._block_counters = counters.get("block_counters", {})
                    else:
                        # Fallback: restore counters from existing citations
                        self._restore_counters_from_citations()
            except Exception as e:
                print(f"⚠️ Failed to load citation file: {e}")
                self._citations = {}
        else:
            self._citations = {}

    def _restore_counters_from_citations(self):
        """Restore citation counters from existing citations to avoid ID conflicts"""
        for citation_id in self._citations.keys():
            if citation_id.startswith("PLAN-"):
                try:
                    num = int(citation_id.replace("PLAN-", ""))
                    self._plan_counter = max(self._plan_counter, num)
                except ValueError:
                    pass
            elif citation_id.startswith("CIT-"):
                try:
                    parts = citation_id.replace("CIT-", "").split("-")
                    if len(parts) == 2:
                        block_num = parts[0]
                        seq_num = int(parts[1])
                        if block_num not in self._block_counters:
                            self._block_counters[block_num] = 0
                        self._block_counters[block_num] = max(
                            self._block_counters[block_num], seq_num
                        )
                except (ValueError, IndexError):
                    pass

    def _save_citations(self):
        """Save citation information to JSON file"""
        try:
            data = {
                "research_id": self.research_id,
                "updated_at": datetime.now().isoformat(),
                "citations": self._citations,
                "counters": {
                    "plan_counter": self._plan_counter,
                    "block_counters": self._block_counters,
                },
            }
            with open(self.citations_file, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"⚠️ Failed to save citation file: {e}")

    def add_citation(
        self,
        citation_id: str,
        tool_type: str,
        tool_trace: Any,
        raw_answer: str,  # Raw answer JSON string
        tool_metadata: dict[str, Any] | None = None,
    ) -> bool:
        """
        Add citation information

        Args:
            citation_id: Citation ID
            tool_type: Tool type
            tool_trace: ToolTrace object
            raw_answer: Raw answer (JSON string)
            tool_metadata: Structured ToolResult.metadata for this call, when
                available. Extractors prefer this over reparsing ``raw_answer``
                because tool messages now carry the textual answer rather than
                a JSON payload.

        Returns:
            Whether addition was successful
        """
        try:
            tool_type_lower = tool_type.lower()

            if tool_type_lower in ("rag", "rag_naive", "rag_hybrid"):
                citation_info = self._extract_rag_citation(
                    citation_id, tool_type, raw_answer, tool_trace, tool_metadata
                )
            elif tool_type_lower == "web_search":
                citation_info = self._extract_web_citation(
                    citation_id, tool_type, raw_answer, tool_trace, tool_metadata
                )
            elif tool_type_lower == "paper_search":
                citation_info = self._extract_paper_citation(
                    citation_id, tool_type, raw_answer, tool_trace, tool_metadata
                )
            elif tool_type_lower == "exec":
                citation_info = self._extract_code_citation(citation_id, tool_type, tool_trace)
            else:
                # Unknown tool type, use generic format
                citation_info = self._extract_generic_citation(citation_id, tool_type, tool_trace)

            if citation_info:
                self._citations[citation_id] = citation_info
                self._save_citations()
                return True
            return False
        except Exception as e:
            print(f"⚠️ Failed to add citation (citation_id={citation_id}): {e}")
            return False

    def _extract_rag_citation(
        self,
        citation_id: str,
        tool_type: str,
        raw_answer: str,
        tool_trace: Any,
        tool_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Extract citation information for RAG retrieval with source documents.

        Prefers the structured ``ToolResult.metadata`` for the same reason
        :meth:`_extract_web_citation` does: ``raw_answer`` is the textual
        answer surfaced to the LLM, not a JSON payload, so parsing it usually
        yields no sources at all. Every RAG pipeline normalises what it
        retrieved into ``metadata["sources"]`` (see ``tools/builtin``), which
        is already the shape ``_rag_source_payload`` reads.
        """
        citation_info = {
            "citation_id": citation_id,
            "tool_type": tool_type,
            "query": tool_trace.query,
            "summary": tool_trace.summary,
            "timestamp": tool_trace.timestamp,
            "sources": [],  # List of source documents
        }

        try:
            source_documents, kb_name = _rag_source_payload(tool_metadata)
            if not source_documents:
                # No metadata (older traces, or a tool that only returns text):
                # fall back to parsing the answer, which is what this did before
                # the structured payload reached here.
                documents, answer_kb_name = _rag_source_payload(parse_json_response(raw_answer))
                source_documents = documents
                kb_name = kb_name or answer_kb_name
            sources = [
                source_info
                for index, document in enumerate(source_documents[:5])
                if (source_info := _rag_source_info(document, index))
            ]

            citation_info["kb_name"] = kb_name
            citation_info["sources"] = sources
            citation_info["total_sources"] = len(sources)

        except Exception as e:
            # If parsing fails, still return basic citation info
            print(f"⚠️ Failed to parse RAG source info: {e}")

        return citation_info

    def _extract_web_citation(
        self,
        citation_id: str,
        tool_type: str,
        raw_answer: str,
        tool_trace: Any,
        tool_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Extract citation information for web search with URLs.

        Prefers the structured ``ToolResult.metadata`` (which carries the
        provider's ``citations``/``results`` list) because ``raw_answer`` is
        the textual answer surfaced to the LLM, not a JSON payload.
        """
        citation_info = {
            "citation_id": citation_id,
            "tool_type": tool_type,
            "query": tool_trace.query,
            "summary": tool_trace.summary,
            "timestamp": tool_trace.timestamp,
            "web_sources": [],
        }

        web_sources: list[dict[str, Any]] = []

        candidate_lists: list[Any] = []
        if isinstance(tool_metadata, dict):
            for field_name in ("citations", "results", "web_results", "search_results", "urls"):
                value = tool_metadata.get(field_name)
                if isinstance(value, list) and value:
                    candidate_lists.append(value)
                    break

        if not candidate_lists:
            try:
                answer_data = parse_json_response(raw_answer)
                if isinstance(answer_data, dict):
                    for field_name in (
                        "citations",
                        "results",
                        "web_results",
                        "search_results",
                        "urls",
                    ):
                        value = answer_data.get(field_name)
                        if isinstance(value, list) and value:
                            candidate_lists.append(value)
                            break
            except (json.JSONDecodeError, Exception):
                pass

        for result_list in candidate_lists:
            for result in result_list:
                if not isinstance(result, dict):
                    continue
                url = result.get("url") or result.get("link") or ""
                if not url:
                    continue
                snippet = result.get("snippet") or result.get("description") or ""
                web_sources.append(
                    {
                        "title": result.get("title", ""),
                        "url": url,
                        "snippet": snippet[:200],
                        "domain": result.get("domain", ""),
                    }
                )

        citation_info["web_sources"] = web_sources
        citation_info["total_sources"] = len(web_sources)
        return citation_info

    def _extract_paper_citation(
        self,
        citation_id: str,
        tool_type: str,
        raw_answer: str,
        tool_trace: Any,
        tool_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Extract citation information for paper search - supports multiple papers.

        Prefers ``tool_metadata['papers']`` (set by ``PaperSearchToolWrapper``)
        because the tool message ``content`` is a markdown listing rather than
        a JSON payload.
        """
        citation_info = {
            "citation_id": citation_id,
            "tool_type": tool_type,
            "query": tool_trace.query,
            "summary": tool_trace.summary,
            "timestamp": tool_trace.timestamp,
            "papers": [],
        }

        try:
            papers: list[Any] = []
            if isinstance(tool_metadata, dict):
                meta_papers = tool_metadata.get("papers")
                if isinstance(meta_papers, list):
                    papers = meta_papers
            if not papers:
                answer_data = parse_json_response(raw_answer)
                if isinstance(answer_data, dict):
                    papers = answer_data.get("papers", []) or []

            if not papers:
                return citation_info

            # Process ALL papers (up to 5 for practicality)
            processed_papers = []
            for paper in papers[:5]:
                # Format authors
                authors = paper.get("authors", [])
                author_str = ", ".join(authors[:3])  # Display at most 3 authors
                if len(authors) > 3:
                    author_str += " et al."

                paper_info = {
                    "title": paper.get("title", ""),
                    "authors": author_str,
                    "authors_list": authors,
                    "year": paper.get("year", ""),
                    "url": paper.get("url", ""),
                    "arxiv_id": paper.get("arxiv_id", ""),
                    "abstract": paper.get("abstract", "")[:300],  # Truncate abstract
                    "doi": paper.get("doi", ""),
                    "venue": paper.get("venue", paper.get("journal", "")),
                }
                processed_papers.append(paper_info)

            citation_info["papers"] = processed_papers
            citation_info["total_papers"] = len(processed_papers)

            if processed_papers:
                primary = processed_papers[0]
                citation_info["title"] = primary["title"]
                citation_info["authors"] = primary["authors"]
                citation_info["authors_list"] = primary["authors_list"]
                citation_info["year"] = primary["year"]
                citation_info["url"] = primary["url"]
                citation_info["arxiv_id"] = primary["arxiv_id"]

            return citation_info
        except Exception as e:
            print(f"⚠️ Failed to parse paper citation: {e}")
            # Still return the basic citation info
            return citation_info

    def _extract_code_citation(
        self, citation_id: str, tool_type: str, tool_trace: Any
    ) -> dict[str, Any]:
        """Extract citation information for code execution"""
        return {
            "citation_id": citation_id,
            "tool_type": tool_type,
            "query": tool_trace.query,  # Code content
            "summary": tool_trace.summary,
            "timestamp": tool_trace.timestamp,
        }

    def _extract_generic_citation(
        self, citation_id: str, tool_type: str, tool_trace: Any
    ) -> dict[str, Any]:
        """Extract generic citation information (unknown tool type)"""
        return {
            "citation_id": citation_id,
            "tool_type": tool_type,
            "query": tool_trace.query,
            "summary": tool_trace.summary,
            "timestamp": tool_trace.timestamp,
        }

    def get_citation(self, citation_id: str) -> dict[str, Any] | None:
        """Get citation information for specified citation ID"""
        return self._citations.get(citation_id)

    def get_all_citations(self) -> dict[str, dict[str, Any]]:
        """Get all citation information"""
        return self._citations.copy()

    def format_citation_for_report(self, citation_id: str) -> str | None:
        """Render a reference-list entry for ``citation_id`` as HTML.

        Output may include ``<em>``, ``<a>``, and ``<br>`` tags. All
        user-controlled fields are HTML-escaped inside this method so the
        caller can drop the result directly into the page without an extra
        escape pass.
        """
        citation = self.get_citation(citation_id)
        if not citation:
            return None

        tool_type = citation.get("tool_type", "").lower()

        if tool_type == "paper_search":
            return self._format_paper_search_apa(citation)

        if tool_type in ("rag", "rag_naive", "rag_hybrid"):
            query = html.escape(str(citation.get("query", "")))
            kb_name = citation.get("kb_name", "")
            sources = citation.get("sources", []) or []

            parts = [f"RAG: {query}"]
            if kb_name:
                parts.append(f"[KB: {html.escape(str(kb_name))}]")
            source_titles = [
                html.escape(str(s.get("title") or s.get("source_file") or ""))
                for s in sources[:3]
                if s
            ]
            source_titles = [t for t in source_titles if t]
            if source_titles:
                parts.append(f"[Sources: {', '.join(source_titles)}]")
            return " ".join(parts)

        if tool_type == "web_search":
            return self._format_web_search_with_links(citation)

        tool_type_display = {"exec": "Code Execution"}.get(tool_type, tool_type)
        query = html.escape(str(citation.get("query", "")))
        return f"{html.escape(str(tool_type_display))}: {query}"

    def _format_paper_search_apa(self, citation: dict[str, Any]) -> str | None:
        """Render each paper in a paper_search citation as a separate APA-style
        entry, joined by ``<br>``.

        APA pattern used: ``Authors (Year). *Title*. arXiv. <url>``. Fields
        that are missing are skipped without leaving stray punctuation.
        """
        papers: list[dict[str, Any]] = list(citation.get("papers") or [])
        if not papers:
            # Fallback for citations that only carry top-level fields.
            fallback = {
                "title": citation.get("title", ""),
                "authors": citation.get("authors", ""),
                "year": citation.get("year", ""),
                "url": citation.get("url", ""),
                "arxiv_id": citation.get("arxiv_id", ""),
            }
            if any(fallback.values()):
                papers = [fallback]
        entries: list[str] = []
        for paper in papers:
            entry = self._format_one_apa(paper)
            if entry:
                entries.append(entry)
        if not entries:
            return None
        return "<br>".join(entries)

    @staticmethod
    def _format_one_apa(paper: dict[str, Any]) -> str | None:
        authors_raw = paper.get("authors") or paper.get("authors_list") or ""
        if isinstance(authors_raw, list):
            authors = ", ".join(str(a) for a in authors_raw[:3] if a)
            if len(authors_raw) > 3:
                authors += " et al."
        else:
            authors = str(authors_raw).strip()
        year = str(paper.get("year") or "").strip()
        title = str(paper.get("title") or "").strip()
        url = str(paper.get("url") or "").strip()
        arxiv_id = str(paper.get("arxiv_id") or "").strip()
        if not (title or authors):
            return None
        if not url and arxiv_id:
            url = f"https://arxiv.org/abs/{arxiv_id}"

        pieces: list[str] = []
        if authors:
            pieces.append(html.escape(authors))
        if year:
            pieces.append(f"({html.escape(year)}).")
        elif pieces:
            pieces[-1] = pieces[-1] + "."
        if title:
            pieces.append(f"<em>{html.escape(title)}</em>.")
        pieces.append("arXiv.")
        if url:
            safe_url = html.escape(url, quote=True)
            pieces.append(f'<a href="{safe_url}">{html.escape(url)}</a>')
        return " ".join(pieces)

    @staticmethod
    def _format_web_search_with_links(citation: dict[str, Any]) -> str:
        query = str(citation.get("query") or "").strip()
        web_sources = citation.get("web_sources") or []
        head = "Web Search"
        if query:
            head = f"Web Search: {html.escape(query)}"
        link_items: list[str] = []
        for source in web_sources:
            url = str(source.get("url") or "").strip()
            if not url:
                continue
            safe_url = html.escape(url, quote=True)
            title = str(source.get("title") or "").strip() or url
            link_items.append(f'<a href="{safe_url}">{html.escape(title)}</a>')
        if not link_items:
            return head
        return head + "<br>" + "<br>".join(link_items)

    # ========== Async thread-safe methods for parallel mode ==========

    async def generate_research_citation_id_async(self, block_id: str) -> str:
        """
        Thread-safe async version of generate_research_citation_id for parallel mode

        Args:
            block_id: Block ID (e.g., "block_3")

        Returns:
            Citation ID in CIT-X-XX format
        """
        async with self._lock:
            return self.generate_research_citation_id(block_id)

    async def add_citation_async(
        self,
        citation_id: str,
        tool_type: str,
        tool_trace: Any,
        raw_answer: str,
        tool_metadata: dict[str, Any] | None = None,
    ) -> bool:
        """Thread-safe async version of :meth:`add_citation`."""
        async with self._lock:
            return self.add_citation(citation_id, tool_type, tool_trace, raw_answer, tool_metadata)


__all__ = ["CitationManager"]
