"""
System/Routines/Desktop.py — routines as Orion runs them on this laptop.

Main.py builds a host (System/Routines/Host.py) and calls Attach(). The first time,
the built-in routines are created from what Orion did before routines, keeping
their settings (Migrate):

    Opening briefing   at start-up, on if the Morning brief switch was on
                       (Main.SendStartupBriefing, top world news)
    Check-in           after 15 quiet minutes, at most every 20 (Actions/Proactive.py,
                       Main.RunProactiveMode), with its three rotating subjects
    News watch         every 30 minutes (Actions/BackgroundMonitor.py, Main.RunBackgroundMonitor)
    quiet hours        23:00-07:00, the night System/Talk.py always kept
    reminders          every pending OS reminder (Actions/Reminder.py scripts) also
                       becomes a one-off routine, so Orion says it when running

They stay routines from then on: switch them off, move the briefing to 08:30,
change its topic or the check-in's subjects, by voice or on the General page.
If anything here fails, Main.py keeps _routines None and runs the old schedules.
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

_lock = threading.Lock()
_engine = None

DEFAULT_QUIET = "23:00-07:00"           # System/Talk.py's night, now the app's quiet hours
DEFAULT_TOPIC = "top world news today"

# The check-in's three subjects, in rotation (were written into Actions/Proactive.py).
DEFAULT_FOCUSES = [
    "Focus on the user's active projects or goals if any are stored. "
    "Ask how something is going, or offer a relevant tip.",
    "Focus on the time of day and the user's wellbeing. "
    "A warm check-in, a reminder to take a break, or something timely.",
    "Focus on something genuinely interesting or useful — "
    "a fact, a suggestion, or a question based on what you know about this person.",
]

_REMINDER_NAME = re.compile(r"^ORIONReminder_(\d{8})_(\d{6})(?:_[0-9a-f]+)?$")


def RoutinesPath() -> Path:
    from Brain.Settings import CONFIG_DIR
    return CONFIG_DIR / "Routines.json"


def PendingReminders(scripts_dir: Path, now: float | None = None) -> list[dict]:
    """OS reminders still to come: [{"task", "at_ts", "message"}] from the scripts
    Actions/Reminder.py writes (each deletes itself once it has fired)."""
    now = time.time() if now is None else now
    out = []
    try:
        files = sorted(Path(scripts_dir).glob("ORIONReminder_*.py"))
    except Exception:
        return out
    for f in files:
        m = _REMINDER_NAME.match(f.stem)
        if not m:
            continue
        try:
            at = datetime.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S").timestamp()
        except ValueError:
            continue
        if at <= now:
            continue
        message = ""
        try:
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.startswith("message = "):
                    message = json.loads(line[len("message = "):])
                    break
        except Exception:
            continue
        if str(message or "").strip():
            out.append({"task": f.stem, "at_ts": at, "message": str(message)})
    return out


def AddReminder(engine, message: str, at_ts: float, task: str = "") -> dict | None:
    """A one-off spoken reminder beside the OS notification (same moment). None if
    that task is already a routine."""
    if task and any((r.get("options") or {}).get("task") == task for r in engine.List()):
        return None
    return engine.Add(name="Reminder: " + message, kind="say", text=message,
                      trigger={"type": "time", "rule": {"type": "once", "at_ts": float(at_ts)}},
                      quiet=False, source="reminder", options={"task": task} if task else None,
                      next_ts=float(at_ts))


def Migrate(engine, brief_enabled: bool, scripts_dir: Path | None = None) -> None:
    """Create the built-in routines once, from the settings Orion had. Merges: a
    built-in already there is left alone, so nothing is ever doubled."""
    if engine.seeded:
        return
    if engine.FindBuiltin("briefing") is None:
        engine.Add(name="Opening briefing", kind="builtin", builtin="briefing",
                   trigger={"type": "startup"}, system=True, enabled=bool(brief_enabled),
                   options={"news": True, "news_topic": DEFAULT_TOPIC, "extra": ""})
    if engine.FindBuiltin("checkin") is None:
        engine.Add(name="Check-in", kind="builtin", builtin="checkin",
                   trigger={"type": "idle", "minutes": 15, "cooldown": 20}, system=True, quiet=True,
                   options={"focuses": list(DEFAULT_FOCUSES)})
    if engine.FindBuiltin("news_watch") is None:
        engine.Add(name="News watch", kind="builtin", builtin="news_watch",
                   trigger={"type": "time", "rule": {"type": "interval", "minutes": 30,
                                                     "start": "00:00", "end": "23:59"}},
                   system=True, quiet=True)
    if not engine.QuietHours():
        engine.SetQuietHours(DEFAULT_QUIET)
    if scripts_dir is not None:
        for p in PendingReminders(scripts_dir):
            try:
                AddReminder(engine, p["message"], p["at_ts"], p["task"])
            except Exception as e:
                print(f"[Routines] reminder {p['task']} not carried over: {e}")
    engine.MarkSeeded()


def Attach(host, log=print):
    """Start the routine engine for this Orion. Returns it; raises if it can't load."""
    global _engine
    with _lock:
        if _engine is None:
            from System.Routines.Engine import RoutineEngine
            eng = RoutineEngine(RoutinesPath(), host, log=log, autostart=False)
            try:
                from Brain.Settings import GetBriefEnabled
                brief = GetBriefEnabled()
            except Exception:
                brief = True
            try:
                from Actions.Reminder import ScriptsDir
                scripts = ScriptsDir()
            except Exception:
                scripts = None
            Migrate(eng, brief, scripts)
            eng.Start()
            _engine = eng
        else:
            _engine.host = host
        return _engine


def Engine():
    return _engine


def BuiltinOptions(name: str) -> dict | None:
    """A built-in routine's options (the briefing's topic...), None without routines."""
    eng = _engine
    found = eng.FindBuiltin(name) if eng else None
    return dict(found.get("options") or {}) if found else None


def SetBuiltinEnabled(name: str, enabled: bool) -> None:
    """The General page's switch for a built-in routine (Morning brief) changed."""
    eng = _engine
    found = eng.FindBuiltin(name) if eng else None
    if found and bool(found["enabled"]) != bool(enabled):
        eng.Update(found["id"], enabled=bool(enabled))


def MirrorBriefSwitch(enabled: bool) -> None:
    """The briefing was switched by voice: the Morning brief setting says the same,
    and the old path (if routines ever fail to load) follows it too."""
    from Brain.Settings import SaveBriefEnabled
    SaveBriefEnabled(bool(enabled))


def QuietNow(dt: datetime | None = None, default: str = DEFAULT_QUIET) -> bool:
    """Is it quiet hours now? Without routines: `default` (Talk.py's old night)."""
    from System.Routines import Rules
    dt = dt or datetime.now()
    window = _engine.QuietHours() if _engine is not None else default
    try:
        return Rules.InWindow(window, dt)
    except ValueError:
        return False
