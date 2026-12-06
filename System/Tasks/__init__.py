"""
System/Tasks — long work that runs in the background while the conversation goes on (port of Mark LVII).

A task is handed to an agent profile (Agents/*.md), works through a tool-calling model one round at a time, is
written to disk after every round, and ends in a report (Reports/*.md), announced by voice and shown in the
content panel.

    Store.py     tasks on disk, one file each, written atomically
    Model.py     one round of a tool-calling model, walking the Gemini ladder
    Agents.py    agent profiles: plain Markdown files, not code
    Tools.py     what a background agent may use, enforced here rather than asked for
    Web.py       reading a web page or PDF in full, public addresses only
    Engine.py    the scheduler, the worker loop, budgets, cancel, steer, resume
    Research.py  deep research: PLAN → INVESTIGATE → REVIEW → WRITE → VERIFY, quotes checked in code
    Desktop.py   Orion's glue: where files live, how results are announced

THE PUBLIC ENTRY POINT (other parts of Orion, e.g. routines, depend on it — keep the name and signature):

    StartTask(goal: str, agent: str = "general", minutes: int = 10) -> str

returns a short sentence for the model (an Outcome line: status=started …, or status=failed … with the
reason). It never raises and never blocks: the result is announced when the task is done.
"""
from System.Tasks.Engine import ACTIVE, TaskEngine  # noqa: F401


def StartTask(goal: str, agent: str = "general", minutes: int = 10) -> str:
    try:
        from System.Tasks import Desktop
        return Desktop.Begin(goal, agent=agent or "general", minutes=minutes, origin="routine")
    except Exception as e:
        from Brain import Outcome
        return Outcome.failed("background_tasks", f"background tasks are unavailable ({type(e).__name__}: {e})")


def Attach(player, quiet=None):
    """Main.py: give the engine Orion's interface (log, content panel, request_say) and a `quiet()` check,
    and resume anything a restart interrupted. Never raises into the caller's startup."""
    from System.Tasks import Desktop
    return Desktop.Attach(player, quiet)
