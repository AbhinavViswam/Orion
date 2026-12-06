"""
What a background agent may use, decided here in code (port of Mark LVII's core/tasks/tools.py).

An agent profile names the tools it wants; this decides what it gets. The decision is made in code rather
than in the profile or a prompt, because a background agent spends its time reading pages written by
strangers and nothing it reads may widen what it can do.

THE RULES
    Nothing that acts on the computer or on the world. No opening applications, typing, sending messages,
    settings, or files outside the task's own folder. A profile that names such a tool does not get it: the
    tool simply is not in KNOWN. file_processor is allowed only for its reading actions (READ_ACTIONS), and
    only on files inside the task folder.

    The web and private memory are never in the same agent. An agent that can fetch a URL could be told by a
    page to put what it knows about the user into that URL. So an agent with web access is not given
    recall_memory, and its system prompt carries no stored facts. In private mode (Brain/Privacy.py) even an
    agent without the web gets only the non-private facts.

    Files stay in the task's folder. Anything the user attached is copied into it at the start; reads and
    writes resolve inside it and refuse to leave.
"""
from __future__ import annotations

import importlib
import time
from pathlib import Path

from Brain import Outcome

WEB = {"web_search", "search_web", "fetch_page"}
MEMORY = {"recall_memory"}
KNOWN = ("search_web", "web_search", "fetch_page", "notes", "write_file", "file_processor", "recall_memory")
# Orion's own actions a background agent may borrow, by tool name → module.
_BORROWED = {"web_search": "Actions.WebSearch", "file_processor": "Actions.FileProcessor"}
# file_processor actions that only read. Everything else (convert, extract, run, fix, trim...) writes files
# or runs code, so it is refused.
READ_ACTIONS = {"", "summarize", "summarise", "extract_text", "info", "analyze", "analyse", "stats",
                "describe", "ocr", "explain", "review", "list", "validate", "word_count", "to_bullet",
                "transcribe", "document"}
MAX_WRITE = 2_000_000

_DECLS = {
    "search_web": {
        "name": "search_web",
        "description": ("Search the web and get a list of results — title, address and snippet — to choose which "
                        "pages to read with fetch_page. Try several phrasings, and other languages where the topic "
                        "is better covered. news=true for recent news articles."),
        "parameters": {"type": "OBJECT", "properties": {
            "query": {"type": "STRING"},
            "max_results": {"type": "INTEGER", "description": "3-15, default 8"},
            "news": {"type": "BOOLEAN"}},
            "required": ["query"]},
    },
    "fetch_page": {
        "name": "fetch_page",
        "description": ("Read a web page or an online PDF in full — the page's own text, not a search snippet. Use "
                        "it on the most promising results before relying on them. Public http(s) addresses only."),
        "parameters": {"type": "OBJECT", "properties": {
            "url": {"type": "STRING", "description": "the full address, starting with http"},
            "max_chars": {"type": "INTEGER", "description": "how much text to return, 2000-40000 (default 15000)"}},
            "required": ["url"]},
    },
    "notes": {
        "name": "notes",
        "description": ("Your working notes for this task, kept on disk. add = record one finding, with the URL it "
                        "came from; read = get them all back. Long tasks trim old tool results out of your memory "
                        "to save space — your notes are never trimmed, so note everything you will need."),
        "parameters": {"type": "OBJECT", "properties": {
            "action": {"type": "STRING", "enum": ["add", "read"]},
            "text": {"type": "STRING", "description": "for add: the finding and its source"}},
            "required": ["action"]},
    },
    "write_file": {
        "name": "write_file",
        "description": ("Save a file for the user in this task's folder — a table as CSV, a draft, collected data. "
                        "Returns where it was saved."),
        "parameters": {"type": "OBJECT", "properties": {
            "path": {"type": "STRING", "description": "a file name, e.g. comparison.csv"},
            "content": {"type": "STRING"}},
            "required": ["path", "content"]},
    },
    "recall_memory": {
        "name": "recall_memory",
        "description": "Look up a stored fact about the user. Empty query lists all.",
        "parameters": {"type": "OBJECT", "properties": {"query": {"type": "STRING"}}},
    },
}


def Inside(root: Path, rel: str) -> Path:
    """`rel` resolved inside `root`; PermissionError when it would leave it."""
    root = Path(root).resolve()
    given = Path(str(rel or ""))
    target = (given if given.is_absolute() else root / given).resolve()
    if target != root and root not in target.parents:
        raise PermissionError("that path is outside this task's folder")
    return target


def Allowed(wanted) -> list[str]:
    """The tools an agent asking for `wanted` really gets: known ones only, and never the web together with
    the user's memory (the web wins: memory is dropped)."""
    names = [n for n in dict.fromkeys(wanted or []) if n in KNOWN]
    if WEB & set(names):
        names = [n for n in names if n not in MEMORY]
    return names


class TaskTools:
    def __init__(self, workdir: Path, wanted, log=print, fetch=None, search=None):
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self._log = log
        dropped = [n for n in (wanted or []) if n not in KNOWN]
        if dropped:
            log(f"[Tasks] not available to background agents: {', '.join(dropped)}")
        self.names = Allowed(wanted)
        self._borrowed: dict = {}
        self._fetch = fetch            # tests: a FetchDocument stand-in
        self._search_fn = search       # tests: (query, n, news) -> rows
        # Called with (requested_url, document) for every page read in full: the research runner keeps the
        # text to check quotes against.
        self.on_page = None

    @property
    def has_web(self) -> bool:
        return bool(WEB & set(self.names))

    def _Action(self, name: str) -> dict:
        if name not in self._borrowed:
            tool = getattr(importlib.import_module(_BORROWED[name]), "TOOL", None)
            if not (isinstance(tool, dict) and callable(tool.get("handler"))):
                raise RuntimeError(f"{_BORROWED[name]} has no usable TOOL")
            self._borrowed[name] = tool
        return self._borrowed[name]

    def Declarations(self) -> list[dict]:
        out = []
        for name in self.names:
            if name in _DECLS:
                out.append(dict(_DECLS[name]))
                continue
            try:
                tool = self._Action(name)
            except Exception as e:
                self._log(f"[Tasks] {name} unavailable: {e}")
                continue
            desc = tool["description"]
            if name == "file_processor":
                desc = ("Read, summarise or analyse a file in this task's folder. Files the user attached are in "
                        "inputs/. file_path is relative to the task's folder. Reading actions only: summarize, "
                        "extract_text, info, analyze, stats, describe, ocr, explain, review, list, validate.")
            elif name == "web_search":
                desc = ("A quick synthesised answer from a search engine, with sources. Good for orienting; for "
                        "evidence, read the pages themselves with fetch_page. mode: search | news | research | "
                        "price | compare.")
            out.append({"name": name, "description": desc, "parameters": tool["parameters"]})
        return out

    def Execute(self, name: str, args: dict) -> str:
        args = dict(args or {})
        if name not in self.names:
            return Outcome.failed(name, "this tool is not available to this agent")
        try:
            if name == "fetch_page":
                return self._FetchPage(args)
            if name == "search_web":
                return self._Search(args)
            if name == "notes":
                return self._Notes(args)
            if name == "write_file":
                return self._Write(args)
            if name == "recall_memory":
                return self._Recall(args)
            from System.ActionLoader import CallHandler
            if name == "file_processor":
                action = str(args.get("action") or "").strip().lower()
                if action not in READ_ACTIONS:
                    return Outcome.failed(name, f"'{action}' changes or runs files; background tasks only read")
                if not args.get("file_path"):
                    return Outcome.failed(name, "file_path is required")
                args["file_path"] = str(Inside(self.workdir, args["file_path"]))
                args.pop("path", None)
            result = str(CallHandler(self._Action(name)["handler"], args, {}) or "Done.")
            if "<<<UNTRUSTED" not in result and name in ("file_processor", "web_search"):
                result = Outcome.Untrusted("file" if name == "file_processor" else "web", result)
            return result
        except Exception as e:
            return Outcome.failed(name, f"{type(e).__name__}: {e}")

    # ── native tools ─────────────────────────────────────────────────────────
    def _FetchPage(self, args: dict) -> str:
        from System.Tasks import Web

        url = str(args.get("url") or "").strip()
        try:
            doc = (self._fetch or Web.FetchDocument)(url)
        except (Web.Refused, Web.FetchError) as e:
            return Outcome.failed("fetch_page", str(e), url=url)
        if self.on_page is not None:
            try:
                self.on_page(url, doc)
            except Exception as e:
                self._log(f"[Tasks] page hook failed: {e}")
        return Web.FormatPage(doc, args.get("max_chars") or 15_000)

    def _Search(self, args: dict) -> str:
        query = " ".join(str(args.get("query") or "").split())
        if not query:
            return Outcome.failed("search_web", "search needs a query")
        try:
            n = max(3, min(15, int(args.get("max_results") or 8)))
        except (TypeError, ValueError):
            n = 8
        news = bool(args.get("news"))
        if self._search_fn is not None:
            rows = self._search_fn(query, n, news)
        else:
            from Actions.WebSearch import DdgNews, DdgSearch
            rows = DdgNews(query, max_results=n) if news else DdgSearch(query, max_results=n)
        rows = [r for r in rows or [] if r.get("url")]
        if not rows:
            return Outcome.failed("search_web", "no results — try other words or another language", query=query)
        lines = [f"Results for: {query}"]
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. {r.get('title', '')}\n   {r['url']}\n   {(r.get('snippet') or '')[:300]}")
        return Outcome.Untrusted("web", "\n".join(lines))

    def _Notes(self, args: dict) -> str:
        path = self.workdir / "notes.md"
        if str(args.get("action") or "read").lower() == "add":
            text = " ".join(str(args.get("text") or "").split())
            if not text:
                return Outcome.failed("notes", "add needs the text of the note")
            with path.open("a", encoding="utf-8") as fh:
                fh.write(f"- [{time.strftime('%H:%M')}] {text}\n")
            with path.open(encoding="utf-8") as fh:
                count = sum(1 for _ in fh)
            return Outcome.done("notes", added=True, total_notes=count)
        if not path.exists():
            return "No notes yet."
        # The notes are the agent's own words, but they carry what pages said: still data.
        return Outcome.Untrusted("task-notes", path.read_text(encoding="utf-8")[-60_000:])

    def _Write(self, args: dict) -> str:
        content = str(args.get("content") or "")
        if len(content.encode("utf-8")) > MAX_WRITE:
            return Outcome.failed("write_file", "that is larger than 2 MB")
        target = Inside(self.workdir / "files", str(args.get("path") or "").strip() or "output.txt")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        return Outcome.done("write_file", saved=str(target), bytes=target.stat().st_size)

    def _Recall(self, args: dict) -> str:
        if self.has_web:                       # belt and braces: Allowed() already removed it
            return Outcome.failed("recall_memory", "not available to an agent that reads the web")
        from Brain import Memory, Privacy
        text = Memory.SearchMemory(str(args.get("query") or ""), limit=8)
        if Privacy.On():
            text = Privacy.SplitMemory(text)[0]
        return text
