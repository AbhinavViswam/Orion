"""
System/Routines/Engine.py — the routine store and the scheduler.

Ported from Mark-LVIII core/routines/engine.py. A tick every few seconds asks each
enabled routine: is it due, and can it be delivered now? The ones that are, run.

TRIGGERS
    time     a rule from Rules.py. Due when its next moment has passed.
    startup  once per run of Orion, the first time it can speak.
    idle     the user has been quiet for N minutes; at most every M minutes.

LATE, ON PURPOSE
    A routine that speaks needs a connected Orion that is not talking and not
    locked. When it is due and that is not true, it waits — only as long as it
    still makes sense: a reminder two hours, an instruction forty-five minutes, a
    background task six hours. Past that it is skipped, logged, and moved to its
    next time. That is also how a routine that fell due while the laptop was off
    is handled when Orion comes back. A background task needs nobody listening.

QUIET HOURS
    One window for the whole app. Routines marked `quiet` (the unprompted ones:
    check-in, news watch) are held back inside it. A routine set for an exact time
    is not: 06:30 inside a 23:00-07:00 window was chosen on purpose.

The engine knows nothing about Qt, Main.py or Gemini. It talks to a host:
    Ready() -> bool           can something be said right now
    IdleSeconds() -> float    how long the user has been quiet
    Say(text)                 speak a fixed reminder
    Prompt(text)              give Orion an instruction now (tools allowed)
    Builtin(name, options)    run a built-in routine (briefing, checkin, news_watch)
    StartTask(text, agent, minutes)
    Log(text)                 a line for the activity log
"""
from __future__ import annotations

import json
import secrets
import threading
import time
import traceback
from datetime import datetime
from pathlib import Path

from System.Routines import Rules as R

KINDS = ("say", "prompt", "task", "builtin")
GRACE = {"say": 2 * 3600, "prompt": 45 * 60, "builtin": 45 * 60, "task": 6 * 3600}
STARTUP_WINDOW = 3 * 60     # a startup routine that could not speak by then is skipped
CALM_SECONDS = 10           # a timed routine does not cut into what the user is saying


def LocalDt(ts: float) -> datetime:
    """Naive local time: arithmetic on it follows the machine's clock, DST included."""
    return datetime.fromtimestamp(ts)


def _NewId() -> str:
    return "r" + secrets.token_hex(3)


def ReadJson(path: Path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None


def WriteJson(path: Path, doc: dict) -> None:
    from Brain.Settings import AtomicWrite
    AtomicWrite(Path(path), json.dumps(doc, indent=2, ensure_ascii=False))


class RoutineEngine:
    def __init__(self, path, host, clock=time.time, mono=time.monotonic, tick: float = 5.0,
                 log=print, autostart: bool = True):
        self.path = Path(path)
        self.host = host
        self._clock, self._mono, self._tick, self._log = clock, mono, tick, log
        self._lock = threading.RLock()
        self._firing = threading.local()
        self._doc = self._Load()           # raises on a broken file: the caller falls back
        self._session_at: float | None = None
        self._startup_done: set[str] = set()
        self._idle_last: dict[str, float] = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        if autostart:
            self.Start()

    # ── storage ──────────────────────────────────────────────────────────────
    def _Load(self) -> dict:
        doc = ReadJson(self.path)
        if doc is None:
            doc = {}
        if not isinstance(doc, dict) or not isinstance(doc.get("routines", []), list):
            raise ValueError(f"{self.path.name} is not a routines file")
        doc.setdefault("version", 1)
        doc.setdefault("quiet_hours", "")
        doc.setdefault("routines", [])
        for r in doc["routines"]:           # a routine missing its shape is a broken file
            if not isinstance(r, dict) or not {"id", "kind", "trigger"} <= set(r):
                raise ValueError(f"{self.path.name} has a routine without id/kind/trigger")
        return doc

    def _Save(self) -> None:
        WriteJson(self.path, self._doc)

    @property
    def seeded(self) -> bool:
        return bool(self._doc.get("seeded"))

    def MarkSeeded(self) -> None:
        with self._lock:
            self._doc["seeded"] = True
            self._Save()

    # ── lifecycle ────────────────────────────────────────────────────────────
    def Start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._Loop, daemon=True, name="Routines")
            self._thread.start()

    def Shutdown(self) -> None:
        self._stop.set()
        self._wake.set()

    def Poke(self) -> None:
        """Look again now (Orion just became able to speak, say)."""
        self._wake.set()

    def SessionStarted(self) -> None:
        """Orion connected. Only the first connect of a run counts as starting:
        a reconnect is not a new morning."""
        if self._session_at is None:
            self._session_at = self._mono()
        self._wake.set()

    def _Loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.Tick()
            except Exception:
                traceback.print_exc()
            self._wake.wait(self._tick)
            self._wake.clear()

    def Firing(self) -> dict | None:
        """The routine being carried out on this thread, while the host runs it."""
        r = getattr(self._firing, "routine", None)
        return dict(r) if r else None

    # ── the public surface ───────────────────────────────────────────────────
    def List(self) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._doc["routines"]]

    def Get(self, rid: str) -> dict | None:
        with self._lock:
            r = self._Find(rid)
            return dict(r) if r else None

    def _Find(self, rid: str) -> dict | None:
        return next((r for r in self._doc["routines"] if r["id"] == rid), None)

    def FindBuiltin(self, name: str) -> dict | None:
        with self._lock:
            r = next((r for r in self._doc["routines"] if r.get("builtin") == name), None)
            return dict(r) if r else None

    def Add(self, name: str, kind: str, text: str = "", trigger: dict | None = None,
            options: dict | None = None, agent: str = "general", minutes: int = 10,
            quiet: bool | None = None, builtin: str = "", system: bool = False,
            enabled: bool = True, source: str = "", next_ts: float = 0.0) -> dict:
        """`next_ts` keeps a moment already worked out elsewhere (a reminder carried
        over) instead of computing it from now."""
        if kind not in KINDS:
            raise ValueError(f"kind must be one of {', '.join(KINDS)}")
        if kind != "builtin" and not str(text or "").strip():
            raise ValueError("a routine needs the text it says or the instruction it carries out")
        trigger = self._CheckTrigger(trigger or {})
        r = {"id": _NewId(), "name": " ".join(str(name or text or builtin).split())[:80],
             "kind": kind, "builtin": builtin, "text": str(text or "").strip(),
             "trigger": trigger, "options": dict(options or {}),
             "agent": agent or "general", "minutes": max(1, min(720, int(minutes or 10))),
             "quiet": (trigger["type"] == "idle") if quiet is None else bool(quiet),
             "system": bool(system), "enabled": bool(enabled), "source": source,
             "created": self._clock(), "next_ts": 0.0, "last_run": 0.0, "runs": 0, "last_result": ""}
        if trigger["type"] == "time" and next_ts:
            r["next_ts"] = float(next_ts)
        elif trigger["type"] == "time":
            nxt = R.NextFire(trigger["rule"], LocalDt(self._clock()))
            if nxt is None:
                raise ValueError("that time has already passed")
            r["next_ts"] = nxt.timestamp()
        with self._lock:
            self._doc["routines"].append(r)
            self._Save()
        self._wake.set()
        return dict(r)

    def Update(self, rid: str, **fields) -> dict:
        with self._lock:
            r = self._Find(rid)
            if r is None:
                raise ValueError("no routine with that id")
            if fields.get("trigger"):
                r["trigger"] = self._CheckTrigger(fields.pop("trigger"))
                r["next_ts"] = 0.0
            fields.pop("trigger", None)
            if "options" in fields:
                r["options"] = {**(r.get("options") or {}), **dict(fields.pop("options") or {})}
            for key in ("name", "text", "agent", "minutes", "quiet", "enabled"):
                if key in fields and fields[key] is not None:
                    r[key] = fields[key]
            if r["trigger"]["type"] == "time" and (not r["next_ts"] or fields.get("enabled")):
                nxt = R.NextFire(r["trigger"]["rule"], LocalDt(self._clock()))
                if nxt is None:
                    raise ValueError("that time has already passed")
                r["next_ts"] = nxt.timestamp()
            self._Save()
            out = dict(r)
        self._wake.set()
        return out

    def Remove(self, rid: str) -> bool:
        with self._lock:
            r = self._Find(rid)
            if r is None:
                return False
            if r.get("system"):
                raise ValueError("a built-in routine can be turned off, not deleted")
            self._doc["routines"].remove(r)
            self._Save()
            return True

    def RunNow(self, rid: str) -> str:
        r = self.Get(rid)
        if r is None:
            raise ValueError("no routine with that id")
        return self._Fire(r, manual=True)

    def QuietHours(self) -> str:
        return self._doc.get("quiet_hours") or ""

    def SetQuietHours(self, between: str) -> str:
        text = str(between or "").replace(" ", "")
        if text and text.lower() not in ("off", "none"):
            first, last = R.ParseWindow(text)
            if first == last:
                raise ValueError("quiet hours need a start and an end that differ")
            text = f"{first}-{last}"
        else:
            text = ""
        with self._lock:
            self._doc["quiet_hours"] = text
            self._Save()
        return text

    def InQuiet(self, dt: datetime) -> bool:
        try:
            return R.InWindow(self.QuietHours(), dt)
        except ValueError:
            return False

    def Describe(self, r: dict) -> str:
        t = r["trigger"]
        if t["type"] == "startup":
            return "when Orion starts"
        if t["type"] == "idle":
            return f"after {t['minutes']} min of quiet, at most every {t['cooldown']} min"
        return R.DescribeRule(t["rule"])

    # ── the scheduler ────────────────────────────────────────────────────────
    @staticmethod
    def _CheckTrigger(trigger: dict) -> dict:
        kind = trigger.get("type")
        if kind == "startup":
            return {"type": "startup"}
        if kind == "idle":
            return {"type": "idle", "minutes": max(1, int(trigger.get("minutes") or 15)),
                    "cooldown": max(1, int(trigger.get("cooldown") or 20))}
        if kind == "time" and isinstance(trigger.get("rule"), dict):
            rule = dict(trigger["rule"])
            R.NextFire(rule, LocalDt(time.time()))      # raises on a malformed rule
            return {"type": "time", "rule": rule}
        raise ValueError("trigger must be time (with a rule), startup or idle")

    def _Host(self, method: str, *args, default=None):
        fn = getattr(self.host, method, None)
        if not callable(fn):
            return default
        try:
            return fn(*args)
        except Exception as e:
            self._log(f"[Routines] host.{method} failed: {e}")
            return default

    def Tick(self) -> None:
        now = self._clock()
        dt = LocalDt(now)
        ready = bool(self._Host("Ready", default=False))
        idle = float(self._Host("IdleSeconds", default=0.0) or 0.0)
        for r in self.List():
            if not r.get("enabled"):
                continue
            t = r["trigger"]["type"]
            if t == "startup":
                if r["id"] in self._startup_done or self._session_at is None:
                    continue
                if ready:
                    self._startup_done.add(r["id"])
                    self._Fire(r)
                elif self._mono() - self._session_at > STARTUP_WINDOW:
                    self._startup_done.add(r["id"])
                    self._Note(r["id"], "Orion was not ready after start")
            elif t == "idle":
                if not ready or (r.get("quiet") and self.InQuiet(dt)):
                    continue
                trig = r["trigger"]
                if idle < trig["minutes"] * 60:
                    continue
                last = self._idle_last.get(r["id"])
                if last is not None and self._mono() - last < trig["cooldown"] * 60:
                    continue
                self._idle_last[r["id"]] = self._mono()
                self._Fire(r)
            elif t == "time":
                self.TickTime(r, now, dt, ready and idle >= CALM_SECONDS)

    def TickTime(self, r: dict, now: float, dt: datetime, ready: bool) -> str:
        """One time routine at `now`. Returns what happened: wait, fired, skipped, advanced."""
        nxt = float(r.get("next_ts") or 0)
        if not nxt:
            self._Advance(r["id"], dt)
            return "advanced"
        if now < nxt:
            return "wait"
        late = now - nxt
        if r.get("quiet") and self.InQuiet(dt):
            self._Advance(r["id"], dt, note="held back by quiet hours")
            return "skipped"
        if late > GRACE.get(r["kind"], 45 * 60):
            self._Advance(r["id"], dt, note=f"missed by {late / 60:.0f} min")
            return "skipped"
        if r["kind"] != "task" and not ready:
            return "wait"                                # wait for Orion, within grace
        self._Fire(r)
        self._Advance(r["id"], dt)
        return "fired"

    def _Note(self, rid: str, note: str) -> None:
        with self._lock:
            r = self._Find(rid)
            if r is None:
                return
            self._log(f"[Routines] '{r['name']}' skipped — {note}")
            r["last_result"] = f"skipped: {note}"
            self._Save()

    def _Advance(self, rid: str, dt: datetime, note: str = "") -> None:
        with self._lock:
            r = self._Find(rid)
            if r is None:
                return
            if note:
                self._log(f"[Routines] '{r['name']}' skipped — {note}")
                r["last_result"] = f"skipped: {note}"
                self._Host("Log", f"SYS: Routine '{r['name']}' skipped — {note}")
            nxt = R.NextFire(r["trigger"]["rule"], dt)
            if nxt is None:
                if r.get("system"):
                    r["enabled"] = False
                else:
                    self._doc["routines"].remove(r)       # a one-off that has happened
            else:
                r["next_ts"] = nxt.timestamp()
            self._Save()

    def _Fire(self, r: dict, manual: bool = False) -> str:
        kind = r["kind"]
        self._firing.routine = r
        try:
            # Called directly rather than through _Host: a failure here is the
            # routine's result, and RunNow has to be able to say so.
            if kind == "say":
                self.host.Say(r["text"])
            elif kind == "prompt":
                self.host.Prompt(self.PromptText(r))
            elif kind == "task":
                self.host.StartTask(r["text"], r.get("agent") or "general", int(r.get("minutes") or 10))
            else:
                self.host.Builtin(r["builtin"], dict(r.get("options") or {}))
            result = "ran"
        except Exception as e:
            result = f"failed: {type(e).__name__}: {e}"
            self._log(f"[Routines] '{r['name']}' {result}")
        finally:
            self._firing.routine = None
        if not r.get("system") or manual:
            self._Host("Log", f"SYS: Routine — {r['name']}")
        with self._lock:
            live = self._Find(r["id"])
            if live is not None:
                live.update(last_run=self._clock(), runs=int(live.get("runs") or 0) + 1, last_result=result)
                self._Save()
        return result

    def PromptText(self, r: dict) -> str:
        dt = LocalDt(self._clock())
        return (f"[ROUTINE '{r['name']}' — set up by the user earlier; nobody asked just now]\n"
                f"It is {dt.strftime('%A %d %B %Y, %H:%M')} for the user.\n"
                f"{r['text']}\n"
                "Do it now. Speak to the user in their own language, and use your tools if the "
                "instruction needs them. Keep it brief unless it asks for detail.")
