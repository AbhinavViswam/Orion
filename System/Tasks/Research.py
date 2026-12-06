"""
Deep research, as a method rather than a hope (port of Mark LVII's core/tasks/research.py).

An agent told "research this carefully" in one open loop does three searches, a skim, a confident report and
leaves no record of where any sentence came from. So research runs through stages the engine enforces, and
the model does the thinking inside each one:

    PLAN         the question becomes sub-questions and searches, sized to the budget
    INVESTIGATE  one sub-question at a time: search, read pages in full, and record every finding with its
                 source and an exact quote
    REVIEW       what is thin, single-sourced or contradictory becomes new sub-questions (at most two cycles)
    WRITE        the report is written from the recorded findings, nothing else
    VERIFY       statements that go beyond the findings are corrected

WHAT IS CHECKED IN CODE, NOT ASKED FOR
    Quotes. Every page read in full is kept. A finding's quote is looked up in the text of the page it names
    (QuoteSupport); one that is not there is marked unverified, and the report is told so. A finding recorded
    from a page that was never opened (a search snippet) has its page fetched right then, so the check is
    made rather than skipped.

    Citations. Sources are numbered by the runner. A citation to a number that does not exist becomes [?]
    (FixCitations), and the source list is appended by the runner: the model never writes it.

    Depth. A sub-question declared done after fewer than MIN_SOURCES pages read in full, with most of its time
    left, is sent back once to read more.

Every stage saves its state on the task, so a restart resumes at the stage and sub-question it stopped in.
Running out of quota during VERIFY never costs the report: those calls are soft.
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from urllib.parse import urldefrag

from Brain import Outcome
from System.Tasks.Engine import TrimTurns
from System.Tasks.Model import NoModel
from System.Tasks.Store import ReadJson, WriteJson

MAX_SUBQ = 8
MAX_GAPS = 3
MAX_CYCLES = 2
MIN_SOURCES = 2
WRITE_SHARE = 0.20            # of the time budget kept for review, writing and verifying
MIN_WRITE_SECONDS = 45

FINDING_DECL = {
    "name": "record_finding",
    "description": ("Record one finding for the report. claim = the fact in your own words; source_url = the page "
                    "it came from; quote = a short passage copied EXACTLY from that page which supports it (it is "
                    "checked against the page's text); stance = supports | contradicts | context; date = when the "
                    "source says it happened or was published, if given. Record contradicting evidence too. Only "
                    "recorded findings reach the report."),
    "parameters": {"type": "OBJECT", "properties": {
        "claim": {"type": "STRING"},
        "source_url": {"type": "STRING"},
        "source_title": {"type": "STRING"},
        "quote": {"type": "STRING"},
        "stance": {"type": "STRING", "enum": ["supports", "contradicts", "context"]},
        "date": {"type": "STRING"}},
        "required": ["claim", "source_url", "quote"]},
}

DONE_DECL = {
    "name": "subquestion_done",
    "description": ("Close the current question: summary = at most two plain sentences on what the evidence says, "
                    "in the language of the task; confidence = low | medium | high."),
    "parameters": {"type": "OBJECT", "properties": {
        "summary": {"type": "STRING"},
        "confidence": {"type": "STRING", "enum": ["low", "medium", "high"]}},
        "required": ["summary"]},
}

CHECK_LABEL = {"exact": "quote verified", "partial": "quote partly verified",
               "missing": "QUOTE NOT FOUND ON THE PAGE — unverified",
               "unread": "page could not be read — unverified", "no-quote": "no quote — unverified"}


class _Stop(Exception):
    """Unwind out of the runner: the task has been parked, cancelled or failed."""


def Norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", str(text or "")).casefold()
    # Turkish dotted capital İ casefolds to i + a combining dot; drop the dot so "İstanbul" and "istanbul"
    # compare equal, as a reader would expect.
    text = text.replace(chr(0x307), "")
    return " ".join(re.findall(r"\w+", text))


def QuoteSupport(quote: str, page: str) -> str:
    """exact | partial | missing — is `quote` really on `page`?

    Words only, case and punctuation ignored, because extraction reflows lines and a model reasonably drops a
    comma. Long quotes that were trimmed or joined count as partial when most of their six-word runs are
    present."""
    q, p = Norm(quote), Norm(page)
    if not q or not p:
        return "missing"
    if f" {q} " in f" {p} ":
        return "exact"
    words = q.split()
    if len(words) < 8:
        return "missing"
    padded = f" {p} "
    windows = [" ".join(words[i:i + 6]) for i in range(0, len(words) - 5, 3)]
    hits = sum(1 for w in windows if f" {w} " in padded) / max(1, len(windows))
    return "partial" if hits >= 0.6 else "missing"


def ParseJson(text: str):
    """The first JSON object in a model's reply (fences and prose around it allowed), or None."""
    text = str(text or "")
    dec = json.JSONDecoder()
    for i, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            value, _ = dec.raw_decode(text, i)
        except ValueError:
            continue
        if isinstance(value, dict):
            return value
    return None


def FixCitations(body: str, valid: set) -> str:
    """Every [n] and [n, m] in the report either names a real source or becomes [?]."""
    def One(m):
        nums = [x.strip() for x in m.group(1).split(",")]
        return "[" + ", ".join(x if int(x) in valid else "?" for x in nums) + "]"
    return re.sub(r"\[(\d{1,3}(?:\s*,\s*\d{1,3})*)\](?!\()", One, str(body or ""))


def Renumber(findings: list[dict], known: set) -> dict:
    """Old source number → 1, 2, 3… in the order findings first cite them (sources nobody cited drop out)."""
    used = []
    for f in findings:
        if f["n"] not in used and f["n"] in known:
            used.append(f["n"])
    return {old: i + 1 for i, old in enumerate(used)}


def Plain(text: str, limit: int) -> str:
    """One line of plain text: no Markdown headings or emphasis, no line breaks."""
    text = re.sub(r"[#*_`>|]+", " ", str(text or ""))
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def UrlKey(url: str) -> str:
    url = urldefrag(str(url or "").strip())[0]
    return url[:-1] if url.endswith("/") else url


def _Gaps(reply: dict | None) -> list[dict]:
    return [g for g in ((ParseJson((reply or {}).get("text")) or {}).get("gaps") or [])
            if isinstance(g, dict) and str(g.get("q") or "").strip()][:MAX_GAPS]


class ResearchRunner:
    def __init__(self, engine, tid: str, flags: dict, ask, tools, profile):
        self.e, self.tid, self.flags, self.ask = engine, tid, flags, ask
        self.tools, self.profile = tools, profile
        self.store = engine.store
        self.wd = self.store.Workdir(tid)
        (self.wd / "pages").mkdir(parents=True, exist_ok=True)
        tools.on_page = self._OnPage
        task = self.store.Get(tid)
        self.used_s = float(task["used"]["seconds"])
        self.rounds = int(task["used"]["rounds"])
        self._auto_tried: set[str] = set()

    # ── task state ───────────────────────────────────────────────────────────
    def _Task(self) -> dict:
        return self.store.Get(self.tid)

    def _State(self) -> dict:
        return dict(self._Task().get("research") or {})

    def _SetState(self, **fields) -> None:
        self.store.Mutate(self.tid, lambda t: t.setdefault("research", {}).update(fields))

    def _BudgetS(self) -> float:
        return self._Task()["budget"]["minutes"] * 60.0

    def _Left(self) -> float:
        return self._BudgetS() - self.used_s

    def _Reserve(self) -> float:
        return max(MIN_WRITE_SECONDS, self._BudgetS() * WRITE_SHARE)

    def _RoundsLeft(self) -> int:
        return self._Task()["budget"]["rounds"] - self.rounds

    def _Spend(self, seconds: float, rounds: int = 0) -> None:
        self.used_s += max(0.0, seconds)
        self.rounds += rounds
        self.e._Account(self.tid, self.used_s, self.rounds)

    def _Check(self) -> None:
        if self.flags["halt"]:
            raise _Stop()
        if self.flags["cancel"]:
            self.e._Finish(self.tid, "cancelled")
            raise _Stop()

    def _Wrap(self) -> bool:
        return bool(self.flags["finish"] or self._Task().get("wrap_up") or self._RoundsLeft() <= 2)

    def _Progress(self, text: str) -> None:
        self.e._Event(self.tid, "progress", text)
        self.e._Notify("progress", self.tid, text)

    def _PullSteering(self, turns: list | None = None) -> None:
        notes = self._Task().get("notes_in") or []
        if not notes:
            return
        self.store.Mutate(self.tid, lambda t: (
            t.setdefault("research", {}).setdefault("user_updates", []).extend(notes),
            t.update(notes_in=[])))
        if turns is not None:
            turns.append({"role": "user", "text": "[UPDATE FROM THE USER, while you work]\n"
                                                  + "\n".join(f"- {n}" for n in notes)})

    def _UpdatesBlock(self) -> str:
        ups = self._State().get("user_updates") or []
        return ("\n[UPDATES FROM THE USER]\n" + "\n".join(f"- {u}" for u in ups)) if ups else ""

    # ── model calls ──────────────────────────────────────────────────────────
    def _System(self, phase: str, body: str) -> str:
        base = self.e._SystemPrompt(self._Task(), self.profile, True)
        return f"{base}\n\n[PHASE: {phase}]\n{body.strip()}"

    def _Call(self, system: str, turns: list, decls) -> dict:
        began = self.e._clock()
        try:
            return self.ask(system, TrimTurns(turns), decls)
        except NoModel as err:
            self._Spend(self.e._clock() - began)
            if err.transient:
                self.e._Park(self.tid, str(err))
            else:
                self.e._Finish(self.tid, "failed", error=str(err))
            raise _Stop() from None

    def _SoftCall(self, system: str, turns: list) -> dict | None:
        """A model call whose failure costs only itself: used once the report exists, so running out of quota
        during a check never loses the report."""
        began = self.e._clock()
        try:
            return self.ask(system, TrimTurns(turns), None)
        except NoModel as err:
            self.e._Event(self.tid, "state", "verification skipped: " + str(err)[:120])
            return None
        except Exception as err:          # a check is never worth the report
            self.e._Event(self.tid, "state", f"verification skipped: {type(err).__name__}")
            return None
        finally:
            self._Spend(self.e._clock() - began)

    # ── sources, pages, findings ─────────────────────────────────────────────
    def _Sources(self) -> dict:
        data = ReadJson(self.wd / "sources.json", {})
        return data if isinstance(data, dict) else {}

    def _SaveSources(self, data: dict) -> None:
        WriteJson(self.wd / "sources.json", data)

    @staticmethod
    def _NextN(data: dict) -> int:
        return 1 + max([s["n"] for s in data.values() if s.get("n")] or [0])

    def _Source(self, url: str, title: str = "") -> dict:
        data = self._Sources()
        key = UrlKey(url)
        entry = data.get(key)
        if entry is None:
            entry = {"n": self._NextN(data), "url": url, "title": "", "read": False, "page": ""}
        if title and not entry.get("title"):
            entry["title"] = str(title)[:200]
        data[key] = entry
        self._SaveSources(data)
        return entry

    def _OnPage(self, requested: str, doc: dict) -> None:
        """A page was read in full: keep its text, and give the address it was asked for and the address it
        ended at (after redirects) one number."""
        name = hashlib.sha1(UrlKey(doc["url"]).encode("utf-8")).hexdigest()[:16] + ".txt"
        (self.wd / "pages" / name).write_text(doc["text"], encoding="utf-8")
        data = self._Sources()
        keys = {UrlKey(requested), UrlKey(doc["url"])}
        known = [data[k] for k in keys if k in data]
        entry = dict(known[0]) if known else {"n": self._NextN(data), "url": doc["url"],
                                              "title": "", "read": False, "page": ""}
        entry.update(read=True, page=name, title=entry.get("title") or doc.get("title") or "")
        for k in keys:
            data[k] = entry
        self._SaveSources(data)

    def _PageText(self, url: str) -> str:
        entry = self._Sources().get(UrlKey(url))
        if not entry or not entry.get("page"):
            return ""
        try:
            return (self.wd / "pages" / entry["page"]).read_text(encoding="utf-8")
        except OSError:
            return ""

    def _Findings(self) -> list[dict]:
        path = self.wd / "findings.jsonl"
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                pass
        return out

    def Record(self, sid: int, args: dict) -> str:
        """record_finding: the quote is checked IN CODE against the saved text of the page it names."""
        claim = " ".join(str(args.get("claim") or "").split())[:700]
        url = str(args.get("source_url") or "").strip()
        if not claim or not url.startswith(("http://", "https://")):
            return Outcome.failed("record_finding", "needs the claim and the http(s) source_url it came from")
        page = self._PageText(url)
        if not page and "fetch_page" in self.tools.names and UrlKey(url) not in self._auto_tried:
            # Recorded from a page never opened (a snippet): open it now, so the quote is checked against the
            # page rather than taken on trust.
            self._auto_tried.add(UrlKey(url))
            self.e._Event(self.tid, "tool", f"fetch_page {url[:120]} (to check a quote)")
            self.tools.Execute("fetch_page", {"url": url})
            page = self._PageText(url)
        src = self._Source(url, title=args.get("source_title") or "")
        quote = " ".join(str(args.get("quote") or "").split())[:500]
        if not page:
            support = "unread"
        elif not quote:
            support = "no-quote"
        else:
            support = QuoteSupport(quote, page)
        rec = {"n": src["n"], "subq": sid, "claim": claim, "quote": quote, "support": support,
               "stance": str(args.get("stance") or "supports")[:12], "date": str(args.get("date") or "")[:40]}
        with (self.wd / "findings.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.e._Event(self.tid, "finding", f"[{src['n']}] {claim}")
        reply = Outcome.done("record_finding", source=src["n"], quote_check=support)
        if support == "unread":
            reply += " -- The page could not be read, so this finding counts as unverified."
        elif support == "missing":
            reply += (" -- That quote is not on the page. Copy the exact words from the page, or this finding "
                      "counts as unverified.")
        elif support == "no-quote":
            reply += " -- Without a quote this finding counts as unverified; add the exact words."
        return reply

    # ── the stages ───────────────────────────────────────────────────────────
    def Run(self) -> None:
        now = self.e._clock()
        task = self._Task()
        self.store.Mutate(self.tid, lambda t: t.update(status="running", started=t.get("started") or now))
        if not task.get("started"):
            self.e._Notify("started", self.tid, "")
        self.e._Event(self.tid, "state", "running")
        try:
            while True:
                self._Check()
                phase = self._State().get("phase") or "plan"
                if self._Wrap() and phase in ("plan", "investigate", "review"):
                    self._SetState(phase="write")
                    continue
                if phase == "plan":
                    self._Plan()
                elif phase == "investigate":
                    self._Investigate()
                elif phase == "review":
                    self._Review()
                else:
                    self._Write()
                    return
        except _Stop:
            return

    def _Plan(self) -> None:
        task = self._Task()
        minutes = task["budget"]["minutes"]
        n = 2 if minutes <= 3 else 4 if minutes <= 12 else 6 if minutes <= 40 else MAX_SUBQ
        system = self._System("PLAN", f"""
Plan the research. Do not answer the question yet.
Split it into at most {n} sub-questions that together make a complete answer, most
important first. For each, give 2-4 search queries — in the language the topic is
best documented in, plus the task's language where that helps.
Return ONLY a JSON object:
{{"goal": "the question in one sentence",
  "report_language": "the language the task is written in",
  "complete_answer": "what a complete answer must contain",
  "subquestions": [{{"q": "...", "queries": ["...", "..."]}}]}}""")
        began = self.e._clock()
        self._PullSteering()
        reply = self._Call(system, [{"role": "user", "text": f"[TASK]\n{task['task']}{self._UpdatesBlock()}"}],
                           None)
        self._Spend(self.e._clock() - began, 1)
        data = ParseJson(reply.get("text")) or {}
        subqs = [s for s in (data.get("subquestions") or [])
                 if isinstance(s, dict) and str(s.get("q") or "").strip()]
        if not subqs:
            subqs = [{"q": task["task"], "queries": []}]
        plan = {"goal": str(data.get("goal") or task["task"])[:600],
                "language": str(data.get("report_language") or "")[:40],
                "complete": str(data.get("complete_answer") or "")[:800],
                "subqs": [{"id": i + 1, "q": Plain(s["q"], 300),
                           "queries": [str(x)[:200] for x in (s.get("queries") or [])][:4],
                           "status": "pending", "rounds": 0, "summary": "", "confidence": "",
                           "nudged": False, "gap": False}
                          for i, s in enumerate(subqs[:n])]}
        WriteJson(self.wd / "plan.json", plan)
        self._SetState(phase="investigate", plan=plan, cycle=0)
        self._Progress(f"Plan: {len(plan['subqs'])} questions — " + " | ".join(s["q"] for s in plan["subqs"]))

    def _Mark(self, sid: int, **fields) -> None:
        if "summary" in fields:
            fields["summary"] = Plain(fields["summary"], 400)

        def Fn(t):
            for s in t["research"]["plan"]["subqs"]:
                if s["id"] == sid:
                    s.update(fields)
        self.store.Mutate(self.tid, Fn)

    def _Subq(self, sid: int) -> dict:
        return next(s for s in self._State()["plan"]["subqs"] if s["id"] == sid)

    def _OutOfTime(self) -> bool:
        return self._Wrap() or self._Left() <= self._Reserve()

    def _Investigate(self) -> None:
        for sq in self._State()["plan"]["subqs"]:
            if sq["status"] == "done":
                continue
            self._Check()
            if self._OutOfTime():
                break
            self._Subquestion(sq["id"])
        pending = [s for s in self._State()["plan"]["subqs"] if s["status"] != "done"]
        for s in pending:
            self._Mark(s["id"], status="done", confidence=s.get("confidence") or "low",
                       summary=s.get("summary") or "not investigated: out of time")
        self._SetState(phase="write" if self._OutOfTime() else "review")

    def _Subquestion(self, sid: int) -> None:
        plan = self._State()["plan"]
        sq = next(s for s in plan["subqs"] if s["id"] == sid)
        pending = max(1, sum(1 for s in plan["subqs"] if s["status"] != "done"))
        allot_s = max(30.0, (self._Left() - self._Reserve()) / pending)
        allot_r = max(3, min(30, self._RoundsLeft() // pending))
        began_s, began_r = self.used_s, int(sq.get("rounds") or 0)

        key = f"sq{sid}"
        turns = self.store.LoadTurns(self.tid, key)
        if not turns:
            others = "\n".join(f"  {s['id']}. {s['q']}" + ("  (done)" if s["status"] == "done" else "")
                               for s in plan["subqs"])
            turns = [{"role": "user", "text": (
                f"[RESEARCH GOAL] {plan['goal']}\n[THE PLAN]\n{others}\n\n"
                f"[NOW: QUESTION {sid}] {sq['q']}\n"
                f"Suggested searches: {'; '.join(sq['queries']) or 'your own'}\n"
                f"Time for this question: about {allot_s / 60:.1f} minutes, {allot_r} rounds."
                f"{self._UpdatesBlock()}")}]
            self.store.SaveTurns(self.tid, turns, key)
        self.e._Event(self.tid, "progress", f"Question {sid}: {sq['q']}")

        system = self._System("INVESTIGATE", f"""
Investigate ONE question from the plan.
- Find sources with search_web (several phrasings, other languages where useful), then OPEN
  the best results with fetch_page before recording anything from them. Prefer primary
  sources — the study, the official page, the original announcement — and check how recent
  they are.
- Record every useful fact with record_finding: the claim, the source_url, and a short quote
  copied EXACTLY from the page. Record evidence that contradicts, too.
- The question is done when at least {MIN_SOURCES}-3 independent sources have been read and
  recorded, or when searching only repeats what you have. Then call subquestion_done.
- Only recorded findings reach the report. Do not write the report here.""")
        decls = self.tools.Declarations() + [FINDING_DECL, DONE_DECL]
        seen: dict[str, str] = {}
        wrap_rounds = 0
        while True:
            self._Check()
            self._PullSteering(turns)
            rounds_here = int(self._Subq(sid).get("rounds") or 0) - began_r
            spent_here = self.used_s - began_s
            wrap = self._OutOfTime() or spent_here >= allot_s or rounds_here >= allot_r
            now_decls = decls
            if wrap:
                wrap_rounds += 1
                if wrap_rounds > 2:
                    self._Mark(sid, status="done", confidence="low",
                               summary="closed for time before a summary was written")
                    self.store.SaveTurns(self.tid, turns, key)
                    return
                turns.append({"role": "user", "text": "[WRAP UP THIS QUESTION] Time for it is spent. Record any "
                                                      "findings not yet recorded, then call subquestion_done."})
                now_decls = [FINDING_DECL, DONE_DECL]

            round_began = self.e._clock()
            reply = self._Call(system, turns, now_decls)
            turns.append({"role": "model", "text": reply.get("text") or "", "calls": reply.get("calls") or []})
            calls = reply.get("calls") or []
            if not calls:
                self._Mark(sid, status="done", summary=reply.get("text") or "", confidence="")
                self.store.SaveTurns(self.tid, turns, key)
                self._Spend(self.e._clock() - round_began, 1)
                return
            if reply.get("text"):
                self._Progress(reply["text"])

            results, closed = [], False
            for call in calls:
                if self.flags["cancel"] or self.flags["halt"]:
                    break
                name, args = call["name"], call.get("args") or {}
                if name == "record_finding":
                    res = self.Record(sid, args)
                elif name == "subquestion_done":
                    res, closed = self._Close(sid, args, wrap, spent_here / max(1.0, allot_s))
                elif wrap:
                    res = Outcome.failed(name, "time for this question is spent: record findings and close it")
                else:
                    sig = name + json.dumps(args, sort_keys=True, ensure_ascii=False)
                    if sig not in seen:
                        self.e._Event(self.tid, "tool", f"{name} {self.e._ArgHint(args)}")
                        seen[sig] = self.tools.Execute(name, args)
                    res = seen[sig]
                results.append({"id": call["id"], "name": name, "result": res})
            if len(results) < len(calls):
                turns.pop()
                self.store.SaveTurns(self.tid, turns, key)
                continue
            turns.append({"role": "tool", "results": results})
            self.store.SaveTurns(self.tid, turns, key)
            self._Mark(sid, rounds=int(self._Subq(sid).get("rounds") or 0) + 1)
            self._Spend(self.e._clock() - round_began, 1)
            if closed:
                return

    def _Close(self, sid: int, args: dict, wrapping: bool, used_fraction: float) -> tuple[str, bool]:
        read = {e["n"] for e in self._Sources().values() if e.get("read")}
        mine = {f["n"] for f in self._Findings() if f["subq"] == sid and f["n"] in read}
        sq = self._Subq(sid)
        if not wrapping and not sq.get("nudged") and len(mine) < MIN_SOURCES and used_fraction < 0.6:
            self._Mark(sid, nudged=True)
            return (Outcome.failed("subquestion_done",
                                   f"not yet: findings for this question come from {len(mine)} page(s) read in "
                                   f"full. Read at least {MIN_SOURCES - len(mine)} more independent source(s) "
                                   f"with fetch_page and record what they say — unless you have searched and "
                                   f"there are none; then call this again and say so."), False)
        self._Mark(sid, status="done", summary=str(args.get("summary") or ""),
                   confidence=str(args.get("confidence") or "")[:8])
        return Outcome.done("subquestion_done", question=sid), True

    def _Digest(self, findings: list[dict], renumber: dict | None = None, limit: int = 60_000) -> str:
        plan = self._State().get("plan") or {"subqs": []}
        lines = []
        for sq in plan["subqs"]:
            lines.append(f"\n## Question {sq['id']}: {sq['q']}"
                         + (f"\n(summary: {sq['summary']}; confidence: {sq['confidence'] or '?'})"
                            if sq.get("summary") else ""))
            for f in (x for x in findings if x["subq"] == sq["id"]):
                if renumber is not None and f["n"] not in renumber:
                    continue
                n = renumber.get(f["n"], f["n"]) if renumber else f["n"]
                quote = f' — "{f["quote"]}"' if f["quote"] else ""
                date = f" ({f['date']})" if f["date"] else ""
                stance = "" if f["stance"] == "supports" else f" [{f['stance']}]"
                lines.append(f"[{n}]{stance} {f['claim']}{quote}{date} · {CHECK_LABEL.get(f['support'], f['support'])}")
        text = "\n".join(lines).strip()
        # Findings carry words copied from pages: they reach the model as data.
        text = text if len(text) <= limit else text[:limit] + "\n[findings list truncated]"
        return Outcome.Untrusted("findings", text) if text else ""

    def _Review(self) -> None:
        state = self._State()
        cycle = int(state.get("cycle") or 0)
        if cycle >= MAX_CYCLES or self._Left() <= self._Reserve() * 1.5:
            self._SetState(phase="write")
            return
        self._PullSteering()
        plan = state["plan"]
        system = self._System("REVIEW", f"""
Review the evidence against the goal. Look for: questions with weak or no evidence, claims
that rest on one source or on unverified findings, contradictions not yet resolved, and
anything a complete answer needs that is missing ({plan.get('complete') or 'use judgement'}).
Return ONLY a JSON object: {{"gaps": [{{"q": "a new, specific question", "queries": ["..."],
"why": "..."}}]}} — at most {MAX_GAPS} gaps, and an empty list when the evidence is enough.""")
        began = self.e._clock()
        reply = self._Call(system, [{"role": "user", "text": f"[GOAL] {plan['goal']}{self._UpdatesBlock()}\n\n"
                                                              f"[FINDINGS]\n{self._Digest(self._Findings())}"}], None)
        self._Spend(self.e._clock() - began, 1)
        gaps = _Gaps(reply)
        if not gaps and self._Left() > self._BudgetS() * 0.5 and not state.get("deepened"):
            # "Enough" with more than half the budget unspent is usually modesty, not coverage: ask once what
            # would most improve the report before accepting it.
            self._SetState(deepened=True)
            began = self.e._clock()
            reply = self._Call(system, [{"role": "user", "text": (
                f"[GOAL] {plan['goal']}{self._UpdatesBlock()}\n\n"
                f"[FINDINGS]\n{self._Digest(self._Findings())}\n\n"
                f"[TIME] About {self._Left() / 60:.0f} minutes of the budget left. Before the report is written, "
                f"name up to {MAX_GAPS} follow-up questions that would most improve it: independent confirmation "
                f"of claims that rest on one source, evidence that could contradict the findings, recent changes, "
                f"and what a careful reader would ask next. Return the same JSON; an empty list only if nothing "
                f"would add value.")}], None)
            self._Spend(self.e._clock() - began, 1)
            gaps = _Gaps(reply)
        if not gaps:
            self._SetState(phase="write", cycle=cycle + 1)
            self._Progress("Review: the evidence covers the question")
            return
        next_id = 1 + max(s["id"] for s in plan["subqs"])
        new = [{"id": next_id + i, "q": Plain(g["q"], 300),
                "queries": [str(x)[:200] for x in (g.get("queries") or [])][:4],
                "status": "pending", "rounds": 0, "summary": "", "confidence": "",
                "nudged": False, "gap": True} for i, g in enumerate(gaps)]
        self.store.Mutate(self.tid, lambda t: (t["research"]["plan"]["subqs"].extend(new),
                                                t["research"].update(phase="investigate", cycle=cycle + 1)))
        self._Progress(f"Review: {len(new)} gap(s) to close — " + " | ".join(s["q"] for s in new))

    def _Write(self) -> None:
        task, state = self._Task(), self._State()
        plan = state.get("plan") or {"goal": task["task"], "language": "", "subqs": []}
        findings = self._Findings()
        by_n = {}
        for e in self._Sources().values():
            if e.get("n"):
                by_n[e["n"]] = e
        renumber = Renumber(findings, set(by_n))
        used = list(renumber)
        valid = set(renumber.values())
        language = plan.get("language") or "the language the task is written in"

        system = self._System("WRITE", f"""
Write the research report from the FINDINGS below — and only from them. Write all of it in
{language}, including any note that something could not be verified.
Structure, with Markdown headings:
- a short summary that answers the question first;
- the findings, organised by theme rather than by the order they were found;
- where sources disagree, and what remains uncertain.
Cite findings with their numbers in square brackets, like [3] or [3, 5]. Use only numbers from
the list. A finding marked unverified may be used, with a brief note in {language} that it
could not be confirmed. Do not add a title, and do not write a list of sources — both are
added for you.""")
        began = self.e._clock()
        reply = self._Call(system, [{"role": "user", "text": (
            f"[TASK]\n{task['task']}{self._UpdatesBlock()}\n\n[GOAL] {plan['goal']}\n\n"
            f"[FINDINGS]\n{self._Digest(findings, renumber) or '(nothing was recorded)'}")}], None)
        self._Spend(self.e._clock() - began, 1)
        body = FixCitations((reply.get("text") or "").strip() or "No report could be written.", valid)

        # One verification pass while a model allows it: the model names statements that go beyond the
        # findings, then fixes only those. Both calls are soft: the report already exists.
        if findings:
            check = self._SoftCall(self._System("VERIFY", """
Compare the REPORT with the FINDINGS. List only statements that the findings contradict, or
that claim more than any finding says (a number, a date, a comparison no finding gives). Do not
list a statement just because its finding is marked unverified when the report already says so.
Return ONLY JSON: {"unsupported": [{"statement": "...", "why": "..."}]} — an empty list when
the report stays within its findings."""),
                [{"role": "user", "text": f"[REPORT]\n{body}\n\n[FINDINGS]\n{self._Digest(findings, renumber)}"}])
            problems = [p for p in ((ParseJson((check or {}).get("text")) or {}).get("unsupported") or [])
                        if isinstance(p, dict) and p.get("statement")][:8]
            if problems:
                fixed = self._SoftCall(self._System("REVISE", f"""
Revise the report: for each listed statement, bring it back to what the findings say, or remove
it. Change nothing else. Keep {language} throughout, the headings and the [n] citations.
Return the whole revised report and nothing else."""),
                    [{"role": "user", "text": f"[REPORT]\n{body}\n\n[UNSUPPORTED]\n"
                                              + "\n".join(f"- {p['statement']} ({p.get('why', '')})"
                                                          for p in problems)
                                              + f"\n\n[FINDINGS]\n{self._Digest(findings, renumber)}"}])
                text = ((fixed or {}).get("text") or "").strip()
                if len(text) > len(body) * 0.5:
                    body = FixCitations(text, valid)
                    self._Progress(f"Verified: {len(problems)} statement(s) corrected")
            elif check is not None:
                self._Progress("Verified: the report stays within its findings")

        self._SetState(phase="done")
        self.e._Complete(self.tid, Assemble(body, plan, findings, by_n, renumber, int(state.get("cycle") or 0)))


def Assemble(body: str, plan: dict, findings: list[dict], by_n: dict, renumber: dict, cycles: int) -> str:
    """The report as the user gets it: the body, then the sources (numbered by the engine, in citation order),
    then the method with each question's confidence."""
    used = list(renumber)
    read = sum(1 for n in used if by_n[n].get("read"))
    verified = sum(1 for f in findings if f["support"] in ("exact", "partial"))
    src_lines = [f"{renumber[n]}. {by_n[n].get('title') or by_n[n]['url']} — {by_n[n]['url']}"
                 + ("" if by_n[n].get("read") else "  *(search result only)*") for n in used]
    method = [f"- {s['q']} · confidence: {s.get('confidence') or 'not given'}" for s in plan.get("subqs") or []]
    return "\n".join([
        body.strip(), "", "## Sources", "", "\n".join(src_lines) or "_No sources were recorded._", "",
        "## Questions and confidence", "",
        f"{len(findings)} findings from {len(used)} sources ({read} read in full); "
        f"{verified} of {len(findings)} quotes verified against the page; {cycles} review cycle(s).",
        "", "\n".join(method) or "_No plan was made._"])
