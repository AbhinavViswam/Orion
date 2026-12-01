"""
Protocols: named step lists the user runs by saying the name ("protocol black", "code black") and ends with
"protocol black off". Said in so many words they never reach the model (System/FastCommands.py); this tool is for
Gemini hearing it some other way, and for making one by voice. One list with Ryu on the phone; the engine is
System/Protocols.py, the editor Settings › Protocols.
"""
from System import Protocols as P

PLUGIN = {
    "name": P.PLUGIN_NAME,
    "description": (
        "PROTOCOLS: named lists of steps the user runs by saying the name, e.g. 'protocol black' or 'code black' "
        "(run), 'protocol black off' (put back what it changed). Call run / off AT ONCE when the user says a "
        "protocol's name, without asking. Also: list, create (name without the word protocol, plus steps), delete. "
        "Each step says where it runs: pc, phone (Ryu, through the phone link) or both."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "list (default), run, off, create or delete."},
            "name": {"type": "STRING", "description": "The protocol's name, e.g. 'Black'."},
            "both": {"type": "BOOLEAN", "description": "create: also run its phone steps on the phone (default true)."},
            "steps": {
                "type": "ARRAY",
                "description": "create: what to do, in order, at most 20.",
                "items": {
                    "type": "OBJECT",
                    "properties": {
                        "do": {"type": "STRING", "description": "One of: " + ", ".join(P.ACTIONS)},
                        "value": {"type": "INTEGER", "description": "volume / brightness: percent. wait: seconds. focus: minutes."},
                        "text": {"type": "STRING", "description": "say / notify: the words. open_app / close_app: the app. open_url: the link."},
                        "on": {"type": "STRING", "description": "pc, phone or both. Defaults to where the step can run."},
                    },
                },
            },
        },
        "required": [],
    },
    "tier": "extra",
    "brief": "Say a protocol's name and its steps run at once, here and on your phone.",
}


def run(parameters: dict, player=None) -> str:
    try:
        action = str(parameters.get("action") or "list").strip().lower()
        name = str(parameters.get("name") or "")
        lst = P.All()
        if action == "list":
            return "No protocols yet." if not lst else "\n".join("- " + P.Describe(p) for p in lst)
        if action == "create":
            return _Create(parameters, lst)
        p = P.Find(name)
        if p is None:
            if not lst:
                return "There are no protocols yet."
            return f'No protocol matches "{name}". There are: {", ".join(x["name"] for x in lst)}. Ask which one.'
        if action == "run":
            return P.Run(p)
        if action == "off":
            return P.Off(p)
        if action == "delete":
            P.Delete(p["id"])
            return f"Deleted {P.Title(p)}."
        return "Use action list, run, off, create or delete."
    except Exception as e:
        return f"Protocols failed: {e}"


def _Create(parameters: dict, lst: list[dict]) -> str:
    name = P.CleanName(parameters.get("name") or "")
    if not name:
        return "What should the protocol be called?"
    raw = parameters.get("steps")
    if not isinstance(raw, list) or not raw:
        return "Couldn't read the steps. Each needs do, one of: " + ", ".join(P.ACTIONS) + "."
    steps = []
    for s in raw:
        a = str((s or {}).get("do") or "").strip().lower().replace(" ", "_")
        if a not in P.ACTIONS:
            return f'"{a}" isn\'t a step. Use one of: ' + ", ".join(P.ACTIONS) + "."
        on = str(s.get("on") or "").lower()
        one = {"do": a, "on": on if on in P.WHERE else P.DefaultOn(a)}
        if s.get("value") is not None:
            one["value"] = s.get("value")
        if s.get("text"):
            one["text"] = str(s["text"]).strip()
        steps.append(one)
    existing = next((p for p in lst if P.Norm(p["name"]) == P.Norm(name)), None)
    both = parameters.get("both")
    p = {"id": existing["id"] if existing else P.NewId(), "name": name, "steps": steps,
         "both": bool(both) if both is not None else (existing["both"] if existing else True)}
    problem = P.Problem(P.Clean({**p, "updated": 0}), lst)
    if problem:
        return f"Not saved: {problem}"
    saved = P.Save(p)
    return (("Updated: " if existing else "Saved: ") + P.Describe(saved) +
            f' Say "{P.Title(saved)}" to run it and "{P.Title(saved)} off" to put things back. '
            "Read this back to the user in a sentence so they can correct it.")
