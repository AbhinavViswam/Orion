"""
The task engine as Orion runs it (port of Mark LVII's core/tasks/desktop.py).

Where tasks and reports live on this laptop, and how a finished task reaches the person:
    * a line in the activity log;
    * the result in the content panel (Window.ShowContent);
    * a sentence said by the brain in the user's own language, through the same channel plugins use
      (ui.request_say = Main.PluginSay), once nobody is talking (`quiet`, given by Main.py) — it never cuts in;
    * the phone / Telegram, through AlertBus.Work ("working" / "done"), when the user switched those on;
    * the full report as Markdown in Reports/.

Main.py calls Attach(ui, quiet) once the interface exists, which is also what resumes anything a restart
interrupted. The background_tasks tool and StartTask() call Ensure(), so a routine or a test without Main.py
still gets an engine (it then only logs; Attach later gives it a voice).

PRIVACY
    On-device mode (System/LocalBrain.py, "nothing to a cloud AI") refuses new tasks and parks running ones.
    In private mode (Brain/Privacy.py) a task runs without the user's name, and an agent without the web
    gets only the non-private facts; an agent with the web never gets memory at all (System/Tasks/Tools.py).
"""
from __future__ import annotations

import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from Brain import Outcome

if getattr(sys, "frozen", False):
    BASE = Path(sys.executable).parent
else:
    BASE = Path(__file__).resolve().parent.parent.parent

QUIET_WAIT_S = 600            # how long a finished task waits for a quiet moment before it is said anyway

_lock = threading.Lock()
_engine = None
_player = None
_quiet = None


def TasksDir() -> Path:
    return BASE / "Brain" / "Tasks"


def ReportsDir() -> Path:
    return BASE / "Reports"


def AgentsDir() -> Path:
    return BASE / "Agents"


def _MaxParallel() -> int:
    try:
        from Brain.Settings import LoadApiKeys
        return max(1, min(4, int(LoadApiKeys().get("tasks_max_parallel") or 2)))
    except Exception:
        return 2


def Ensure(player=None, quiet=None):
    global _engine, _player, _quiet
    with _lock:
        if player is not None:
            _player = player
        if quiet is not None:
            _quiet = quiet
        if _engine is None:
            from System.Tasks.Engine import TaskEngine
            _engine = TaskEngine(TasksDir(), ReportsDir(), [AgentsDir()], notify=Notify,
                                 max_parallel=_MaxParallel())
        return _engine


def Attach(player, quiet=None):
    return Ensure(player, quiet)


def Engine():
    return _engine


def WhyNot() -> str:
    """Why a background task may not start now, or ''."""
    try:
        from Brain import Gemini
        if Gemini.BrainMode() == "local":
            return ("on-device mode is on, so nothing goes to a cloud AI; background tasks need Gemini — switch "
                    "the brain to Auto or Gemini to use them")
    except Exception:
        pass
    return ""


def When(at: str, now: datetime | None = None) -> float:
    """'YYYY-MM-DD HH:MM', or 'HH:MM' meaning the next time the clock reads it. Raises ValueError."""
    text = str(at or "").strip()
    now = now or datetime.now()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M"):
        try:
            return datetime.strptime(text, fmt).timestamp()
        except ValueError:
            pass
    try:
        hm = datetime.strptime(text, "%H:%M")
    except ValueError:
        raise ValueError("'at' must be 'YYYY-MM-DD HH:MM' or 'HH:MM'") from None
    when = now.replace(hour=hm.hour, minute=hm.minute, second=0, microsecond=0)
    if when <= now:
        when += timedelta(days=1)
    return when.timestamp()


def Begin(task: str, agent: str = "general", minutes=None, at: str = "", deliver: str = "voice",
          files=None, origin: str = "desk") -> str:
    """Start a task; the answer is an Outcome line for the model."""
    why = WhyNot()
    if why:
        return Outcome.failed("background_tasks", why)
    task = str(task or "").strip()
    if not task:
        return Outcome.failed("background_tasks", "start needs the whole task, in the user's words")
    not_before = 0.0
    if at:
        try:
            not_before = When(at)
        except ValueError as e:
            return Outcome.failed("background_tasks", str(e))
    eng = Ensure()
    try:
        t = eng.Start(task, agent=agent or "general", minutes=minutes, deliver=deliver or "voice",
                      not_before=not_before, files=files, origin=origin)
    except (ValueError, TypeError) as e:
        return Outcome.failed("background_tasks", str(e))
    starts = time.strftime("%Y-%m-%d %H:%M", time.localtime(not_before)) if not_before else "now"
    return Outcome.started("background_tasks", task_id=t["id"], agent=t["agent"],
                           minutes=t["budget"]["minutes"], starts=starts,
                           note="the result is announced when it is done; the conversation carries on meanwhile")


# ── telling the user ─────────────────────────────────────────────────────────

def _Call(method: str, *args) -> bool:
    fn = getattr(_player, method, None)
    if not callable(fn):
        return False
    try:
        fn(*args)
        return True
    except Exception as e:
        print(f"[Tasks] {method} failed: {e}")
        return False


def _Log(text: str) -> None:
    if not _Call("WriteLog", text):
        print(f"[Tasks] {text}")


def _IsQuiet() -> bool:
    try:
        return bool(_quiet()) if callable(_quiet) else True
    except Exception:
        return True


def SayWhenQuiet(instruction: str, wait_s: float = QUIET_WAIT_S, poll: float = 1.0) -> None:
    """Hand `instruction` to the brain once nobody is talking (or after `wait_s`, said anyway: a finished
    task is never dropped). Never blocks the caller."""
    def Go():
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline and not _IsQuiet():
            time.sleep(poll)
        if not _Call("request_say", instruction):
            print("[Tasks] nothing to say it with; it is on the screen and in Reports/")

    threading.Thread(target=Go, daemon=True, name="task-announce").start()


def _Phone(task: dict, state: str, text: str) -> None:
    try:
        from System import AlertBus
        AlertBus.Work(f"task:{task['id']}", text, state)
    except Exception:
        pass


def Notify(event: str, task: dict | None, text: str) -> None:
    if not task:
        return
    title = task.get("title") or ""
    deliver = task.get("deliver") or "voice"
    if event == "started":
        _Log(f"SYS: Background task started — {title}")
        _Phone(task, "working", f"Background task: {title}")
    elif event == "done":
        _Log(f"SYS: Background task finished — {title}")
        if deliver == "silent":
            return
        report = task.get("report") or ""
        result = Outcome.unwrap((task.get("result") or "").strip())
        body = f"{title}\n\n{result}"
        if report:
            body = f"Full report: {report}\n\n{body}"
        _Call("ShowContent", "BACKGROUND TASK", body)
        _Phone(task, "done", f"Background task done: {title}" + (" — the report is on the laptop" if report else ""))
        if deliver == "voice":
            SayWhenQuiet(
                "[BACKGROUND TASK FINISHED] A task the user gave you earlier is done: "
                f"'{(task.get('task') or '')[:200]}'. Tell the user in one or two sentences what came of it — the "
                "headline, not the whole result — and that the full result is on the screen and saved as a report. "
                "Speak in the user's language. Do not call any tool for this.\n"
                + Outcome.Untrusted("task-result", (task.get("result") or "")[:3000]))
    elif event == "failed":
        _Log(f"ERR: Background task failed — {title}: {(task.get('error') or '')[:160]}")
        _Phone(task, "done", f"Background task failed: {title}")
        if deliver != "silent":
            SayWhenQuiet(f"[BACKGROUND TASK FAILED] The background task '{title[:120]}' could not finish: "
                         f"{(task.get('error') or 'unknown reason')[:200]}. Tell the user in one short sentence, in "
                         f"their language. Do not call any tool for this.")
    elif event == "waiting":
        _Log(f"SYS: Background task waiting for a model — {title}")
    elif event == "cancelled":
        _Log(f"SYS: Background task cancelled — {title}")
