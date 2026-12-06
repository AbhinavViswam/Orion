"""
routines — what Orion does on its own, managed by voice (from Mark-LVIII actions/routines.py).

The engine is System/Routines; this turns a tool call into a call on it, and its
answer into facts (Brain/Outcome.py) for the model to say in the user's language.
"""
from __future__ import annotations

from datetime import datetime

BUILTINS = ("briefing", "checkin", "news_watch")
# Words people use for the built-ins, so "turn the check-in off" finds it without an id.
_ALIASES = {"brief": "briefing", "morning brief": "briefing", "opening briefing": "briefing",
            "check-in": "checkin", "check in": "checkin", "proactive": "checkin",
            "news": "news_watch", "news watch": "news_watch", "monitor": "news_watch", "topic watch": "news_watch"}


def Trigger(a: dict) -> dict | None:
    from System.Routines import Rules as R

    on = str(a.get("on") or "").strip().lower()
    if on == "startup":
        return {"type": "startup"}
    if on == "idle":
        return {"type": "idle", "minutes": int(a.get("idle_minutes") or 15),
                "cooldown": int(a.get("cooldown_minutes") or 20)}
    if any(a.get(k) for k in ("at", "time", "monthly_day", "every_minutes")):
        return {"type": "time", "rule": R.RuleFromArgs(a)}
    return None


def Row(eng, r: dict) -> str:
    nxt = ""
    if r["trigger"]["type"] == "time" and r.get("next_ts"):
        nxt = " · next " + datetime.fromtimestamp(r["next_ts"]).strftime("%Y-%m-%d %H:%M")
    what = r["builtin"] if r["kind"] == "builtin" else r["kind"]
    text = f" · \"{r['text'][:70]}\"" if r.get("text") else ""
    opts = r.get("options") or {}
    topic = f" · topic \"{opts['news_topic']}\"" if r.get("builtin") == "briefing" and opts.get("news_topic") else ""
    return (f"{r['id']} [{'on' if r.get('enabled') else 'off'}] {r['name']} ({what}) · "
            f"{eng.Describe(r)}{nxt}{text}{topic}")


def _BuiltinName(value) -> str:
    v = str(value or "").strip().lower()
    return v if v in BUILTINS else _ALIASES.get(v, "")


def routines(parameters: dict, player=None) -> str:
    from Brain import Outcome
    from System.Routines import Desktop

    eng = Desktop.Engine()
    if eng is None:
        return Outcome.failed("routines", "routines are not running in this session")
    a = dict(parameters or {})
    action = str(a.get("action") or "list").strip().lower()
    try:
        if action == "list":
            rows = [Row(eng, r) for r in eng.List()]
            quiet = eng.QuietHours()
            return "\n".join(rows + [f"quiet hours: {quiet or 'off'}"]) if rows else "No routines."

        if action == "add":
            kind = str(a.get("kind") or "").strip().lower()
            if kind not in ("say", "prompt", "task"):
                return Outcome.ask("routines", "should it say a fixed reminder (say), carry out an "
                                               "instruction when the time comes (prompt), or run a "
                                               "background task (task)?")
            trigger = Trigger(a)
            if trigger is None:
                return Outcome.failed("routines", "say when: at, time (+ days), monthly_day, "
                                                  "every_minutes (+ between), or on = startup | idle")
            r = eng.Add(name=a.get("name") or a.get("text") or "", kind=kind, text=a.get("text") or "",
                        trigger=trigger, agent=a.get("agent") or "general", minutes=a.get("minutes") or 10,
                        quiet=a.get("quiet"))
            if player is not None and hasattr(player, "WriteLog"):
                player.WriteLog(f"SYS: Routine added — {r['name']} ({eng.Describe(r)})")
            return Outcome.done("routines", id=r["id"], name=r["name"], when=eng.Describe(r),
                                next=datetime.fromtimestamp(r["next_ts"]).strftime("%Y-%m-%d %H:%M")
                                if r.get("next_ts") else None)

        if action == "quiet_hours":
            value = eng.SetQuietHours(a.get("between") or "")
            return Outcome.done("routines", quiet_hours=value or "off")

        rid = str(a.get("id") or "").strip()
        if not rid and (a.get("builtin") or a.get("name")):
            name = _BuiltinName(a.get("builtin") or a.get("name"))
            found = eng.FindBuiltin(name) if name else None
            if found is None and a.get("name") and not a.get("builtin"):
                want = str(a["name"]).strip().lower()
                found = next((r for r in eng.List() if want and want in r["name"].lower()), None)
            rid = found["id"] if found else ""
        if not rid:
            return Outcome.failed("routines", "which routine? give its id (list shows them) or builtin")

        if action == "update":
            fields = {k: a[k] for k in ("text", "agent", "minutes", "quiet", "enabled") if a.get(k) is not None}
            trigger = Trigger(a)
            if trigger:
                fields["trigger"] = trigger
            options = {k: a[k] for k in ("news_topic", "extra", "news") if a.get(k) is not None}
            if a.get("focuses"):
                options["focuses"] = [str(f) for f in a["focuses"] if str(f).strip()]
            if options:
                fields["options"] = options
            if not fields:
                return Outcome.failed("routines", "update needs something to change")
            r = eng.Update(rid, **fields)
            if r.get("builtin") == "briefing" and "enabled" in fields:
                try:
                    Desktop.MirrorBriefSwitch(r["enabled"])
                except Exception as e:
                    print(f"[Routines] Morning brief setting not updated: {e}")
            return Outcome.done("routines", id=r["id"], name=r["name"], enabled=r["enabled"],
                                when=eng.Describe(r), changed=",".join(fields))

        if action == "remove":
            return (Outcome.done("routines", removed=rid) if eng.Remove(rid)
                    else Outcome.failed("routines", "no routine with that id"))

        if action == "run_now":
            return Outcome.done("routines", id=rid, result=eng.RunNow(rid))

        return Outcome.failed("routines", f"unknown action '{action}'")
    except ValueError as e:
        return Outcome.failed("routines", str(e))


TOOL = {
    "name": "routines",
    "description": (
        "Routines — things Orion does on its own when a moment comes. "
        "add: kind 'say' = speak a fixed reminder (text = the exact words, in the user's language); "
        "kind 'prompt' = carry out an instruction at that moment with your tools (text = the "
        "instruction, e.g. 'tell me the weather and my agenda'); kind 'task' = start a background "
        "task (text = the task, agent, minutes). WHEN, one of: at 'YYYY-MM-DD HH:MM' (once) | "
        "time 'HH:MM' + optional days (numbers 1=Mon…7=Sun; weekdays = [1,2,3,4,5]) | "
        "monthly_day 1-31 + time | every_minutes + optional between 'HH:MM-HH:MM' | on 'startup' | "
        "on 'idle' + idle_minutes. "
        "Built-in routines: builtin 'briefing' (the opening briefing: news_topic, extra, news "
        "true/false), 'checkin' (unprompted check-ins: focuses = what they may be about) and "
        "'news_watch' (the watched topics' headlines). list = all routines with ids; update = change "
        "one by id or builtin (enabled, when, text, and the options above), e.g. 'turn the check-in "
        "off' = update builtin checkin enabled false; remove = delete by id; run_now = do it now; "
        "quiet_hours = between 'HH:MM-HH:MM' when unprompted routines stay silent (empty = off; "
        "something set for an exact time still rings). For a one-off reminder at a date and time, "
        "the reminder tool also shows a system notification."),
    "brief": "Scheduled and automatic routines: add, list, update, remove, run_now, quiet_hours.",
    "tier": "core",
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING",
                       "enum": ["add", "list", "update", "remove", "run_now", "quiet_hours"]},
            "id": {"type": "STRING"},
            "builtin": {"type": "STRING", "enum": list(BUILTINS)},
            "name": {"type": "STRING"},
            "kind": {"type": "STRING", "enum": ["say", "prompt", "task"]},
            "text": {"type": "STRING"},
            "at": {"type": "STRING"},
            "time": {"type": "STRING"},
            "days": {"type": "ARRAY", "items": {"type": "INTEGER"}},
            "monthly_day": {"type": "INTEGER"},
            "every_minutes": {"type": "INTEGER"},
            "between": {"type": "STRING"},
            "on": {"type": "STRING", "enum": ["startup", "idle"]},
            "idle_minutes": {"type": "INTEGER"},
            "cooldown_minutes": {"type": "INTEGER"},
            "enabled": {"type": "BOOLEAN"},
            "quiet": {"type": "BOOLEAN"},
            "agent": {"type": "STRING"},
            "minutes": {"type": "INTEGER"},
            "news_topic": {"type": "STRING"},
            "news": {"type": "BOOLEAN"},
            "extra": {"type": "STRING"},
            "focuses": {"type": "ARRAY", "items": {"type": "STRING"}},
        },
        "required": ["action"],
    },
    "handler": routines,
}
