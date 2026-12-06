"""
background_tasks — hand long work to an agent while the conversation goes on (port of Mark LVII).

The tool is thin on purpose: everything that makes a task survive a restart, respect a budget, wait out a
quota or stay away from the user's computer lives in System/Tasks. This file turns what the model asked for
into a call on the engine and turns the answer back into facts (Brain/Outcome.py) for the model to say in the
user's language.
"""
from __future__ import annotations

from Brain import Outcome


def _Minutes(task: dict) -> str:
    return f"{task['used']['seconds'] / 60:.1f}/{task['budget']['minutes']} min"


def _Row(t: dict) -> str:
    return f"{t['id']} [{t['status']}] {t['agent']} · {t['title']} · {_Minutes(t)}"


def BackgroundTasks(parameters: dict, player=None) -> str:
    from System.Tasks import ACTIVE, Desktop

    a = dict(parameters or {})
    action = str(a.get("action") or "list").strip().lower()

    if action == "start":
        Desktop.Ensure(player)
        files = [a["file_path"]] if a.get("file_path") else None
        return Desktop.Begin(a.get("task") or "", agent=a.get("agent") or "general", minutes=a.get("minutes"),
                             at=a.get("at") or "", deliver=a.get("deliver") or "voice", files=files)

    eng = Desktop.Ensure(player)
    if action == "agents":
        return "\n".join(f"{p.name}: {p.description} (default {p.minutes} min)"
                         for p in eng.Agents(reload=True).values())

    if action == "list":
        rows = [_Row(t) for t in eng.List(10)]
        return "\n".join(rows) if rows else "No background tasks yet."

    tid = str(a.get("task_id") or "").strip()
    tasks = eng.List(50)
    if tid:
        task = eng.Get(tid)
    else:
        # No id: the task this most plausibly means: the latest still running, or for a result, the latest.
        pool = tasks if action == "result" else [t for t in tasks if t["status"] in ACTIVE]
        task = pool[0] if pool else None
    if task is None:
        return Outcome.failed("background_tasks", "no such task" if tid else "there is no task to act on")

    if action == "status":
        recent = [e["text"] for e in task.get("events") or [] if e["kind"] in ("progress", "tool", "finding")][-4:]
        return Outcome.done("background_tasks", task_id=task["id"], status=task["status"],
                            agent=task["agent"], title=task["title"], time=_Minutes(task),
                            rounds=f"{task['used']['rounds']}/{task['budget']['rounds']}",
                            error=task.get("error") or None) + (
            "\n" + Outcome.Untrusted("task-progress", "\n".join(recent)) if recent else "")
    if action == "result":
        if task["status"] != "done":
            return Outcome.done("background_tasks", task_id=task["id"], status=task["status"], note="not finished yet")
        return (Outcome.done("background_tasks", task_id=task["id"], report=task.get("report") or None)
                + "\n" + Outcome.Untrusted("task-result", (task.get("result") or "")[:12_000]))
    if action == "finish":
        ok = eng.Cancel(task["id"], finish=True)
        return (Outcome.started("background_tasks", task_id=task["id"], note="stopping and writing up what was found")
                if ok else Outcome.failed("background_tasks", "that task is not running"))
    if action == "cancel":
        ok = eng.Cancel(task["id"])
        return (Outcome.done("background_tasks", task_id=task["id"], cancelled=True)
                if ok else Outcome.failed("background_tasks", "that task is not running"))
    if action == "steer":
        ok = eng.Steer(task["id"], a.get("note") or "")
        return (Outcome.done("background_tasks", task_id=task["id"], note_added=True)
                if ok else Outcome.failed("background_tasks", "needs a running task and a note"))
    return Outcome.failed("background_tasks", f"unknown action '{action}'")


TOOL = {
    "name": "background_tasks",
    "description": (
        "Long work that runs in the background on this laptop while the conversation carries on: real research, "
        "reading and comparing many sources, writing a report, working through a list — and anything the user "
        "wants done LATER at a set time ('tonight at 2 compare these offers'). Use it when the user gives a time "
        "('research X for ten minutes'), asks for something thorough, in depth, a report, or many sources. For a "
        "quick answer the user is waiting for, use web_search instead. Not for something short you can write "
        "right now in your reply - a poem, a message, an email, a short summary: just write it. "
        "start = hand the task to an agent — agent 'researcher' for research (it plans, reads sources in full, "
        "checks every quote against the page and writes a cited report), 'general' for other work; task = the "
        "whole request, self-contained, in the user's words; minutes = the time budget when the user gives one "
        "('research this for 10 minutes' -> 10); without one, 10 for research, more (20-40) when the user asks "
        "for something thorough; at = start later, 'YYYY-MM-DD HH:MM' or 'HH:MM' local time ('tonight at 2' -> "
        "'02:00'); file_path = a file to work from. After start, say in ONE short sentence that it is under way "
        "— the result is announced by itself when done. "
        "Controlling a running task: 'how is it going' -> status; 'that's enough, write it up' -> finish; "
        "'stop it' -> cancel; 'also look at prices in euros' -> steer with note. list = the tasks and their "
        "state; result = a finished task's result; agents = the available agents. task_id may be left empty to "
        "mean the latest task."),
    "brief": "Hands long or scheduled work (research, reports) to a background agent: start, list, status, "
             "result, finish, cancel, steer.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["start", "list", "status", "result", "finish", "cancel", "steer", "agents"]},
            "task": {"type": "STRING", "description": "for start: the whole task, self-contained"},
            "agent": {"type": "STRING", "description": "for start: researcher | general"},
            "minutes": {"type": "INTEGER", "description": "for start: time budget in minutes"},
            "at": {"type": "STRING", "description": "for start: when to begin, local time"},
            "deliver": {"type": "STRING", "enum": ["voice", "panel", "silent"],
                        "description": "for start: how to announce the result (default voice)"},
            "file_path": {"type": "STRING", "description": "for start: a file to work from"},
            "task_id": {"type": "STRING"},
            "note": {"type": "STRING", "description": "for steer: the new instruction"},
        },
        "required": ["action"],
    },
    "handler": BackgroundTasks,
}
