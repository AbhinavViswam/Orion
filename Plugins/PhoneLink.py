"""
Ryu Link (phone): Orion's reminders, call messages and alerts reach Ryu on the user's phone, through Ryu
Link on this PC. Pairing, the connection and the sending live in System/PhoneBridge.py and System/AlertBus.py;
this file is the settings section (code box, Connect / Disconnect, a switch for each kind of news) and a small tool
so "is my phone connected?" and "connect to Ryu Link" have an answer.
"""
from System import PhoneBridge, Talk
from System.AlertBus import NAMESPACE


def _Label() -> str:
    return "Disconnect" if PhoneBridge.Load() else "Connect"


def _Act(values: dict) -> tuple[bool, str]:
    if PhoneBridge.Load():
        return True, PhoneBridge.Unpair()
    return PhoneBridge.Pair(str(values.get("code") or ""))


PLUGIN_SETTINGS = {
    "namespace": NAMESPACE,
    "title": "Ryu Link (phone)",
    "fields": [
        {"key": "status", "label": "Status", "type": "status", "get": PhoneBridge.BRIDGE.Status},
        {"key": "code", "label": "Code from Ryu Link", "type": "text", "save": False,
         "placeholder": "6-digit code", "hint": "In Ryu Link, click Connect Orion… to get a code."},
        {"key": "send_reminders", "label": "Reminders on the phone", "type": "toggle", "default": True,
         "hint": "When a reminder fires and you're away from the laptop"},
        {"key": "send_calls", "label": "Call messages on the phone", "type": "toggle", "default": True,
         "hint": "Who called and the message the call secretary took"},
        {"key": "send_alerts", "label": "Alerts on the phone", "type": "toggle", "default": True,
         "hint": "Topics you asked Orion to watch, and laptop warnings like a hot CPU"},
        {"key": "send_work", "label": "Orion's long jobs on the phone", "type": "toggle", "default": True,
         "hint": "\"Orion finished the dev agent\", like Claude Code's"},
        {"key": "one_voice", "label": "Let Ryu answer \"Hey Ryu\"", "type": "toggle", "default": True,
         "hint": "Said at the desk, Orion keeps quiet for that turn and still hears it"},
        {"key": "call_quiet", "label": "Quiet during phone calls", "type": "toggle", "default": True,
         "hint": "Orion stops talking and mutes while your phone rings or you're on a call"},
        {"key": "one_briefing", "label": "One morning briefing", "type": "toggle", "default": True,
         "hint": "Whichever gives it first, the other skips it that day"},
        {"key": "phone_state", "label": "Phone battery in the top bar", "type": "toggle", "default": True},
        {"key": "activity", "label": "Shared activity log", "type": "toggle", "default": True,
         "hint": "One line per request on each side, so either can say what you did on the other"},
        {"key": "home", "label": "Mute when you leave home", "type": "toggle", "default": True,
         "hint": "When the phone leaves the home Wi-Fi and nobody is at the laptop"},
        {"key": "memory", "label": "One memory with Ryu", "type": "toggle", "default": True,
         "hint": "Everything either one learns is kept the same on both, automatically; the newest wins"},
        {"key": "privacy", "label": "One private mode with Ryu", "type": "toggle", "default": True,
         "hint": "Private mode and its kinds (⚙ › Privacy) stay the same on both; the newest change wins"},
        {"key": "protocols", "label": "One protocols list with Ryu", "type": "toggle", "default": True,
         "hint": "Protocols (⚙ › Protocols) made or changed on either reach the other; ones set to run on both "
                 "do their share on each"},
        {"key": "talk", "label": "Talk out loud with Ryu", "type": "choice", "options": Talk.LEVELS,
         "default": Talk.DEFAULT_LEVEL,
         "hint": "Orion and Ryu speak to each other when they share something, only while you're at the "
                 "laptop. Click Orion or tap Ryu to stop them"},
    ],
    "action": {"label": _Label, "run": _Act, "busy": "Connecting…"},
}

PLUGIN = {
    "name": "phone_link",
    "description": (
        "Orion's link to Ryu on the user's phone, through Ryu Link on this PC. action 'send' when the user "
        "says 'send this to my phone' / 'put it on my phone': a short note (title + text), a link (url) and/or a "
        "file (file_path, full path on this PC) arrive on the phone. action 'status' answers 'is my phone "
        "connected?' and 'is Ryu on / running on my phone?'. action 'connect' when the user asks to connect or pair Orion with Ryu Link or the phone: "
        "it tells them where to type the code (you cannot type it). action 'activity' answers 'what did I do on "
        "my phone / ask Ryu today?' from the shared activity log. action 'sync_memory' when the user asks to "
        "sync or share memory with Ryu (it also happens by itself). action 'talk' when the user asks you and "
        "Ryu to talk to each other out loud ('you two, talk', 'ask Ryu out loud', 'say hi to Ryu'): "
        "put what about in topic; you then say nothing more yourself, the two of you speak in turns."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "send | status | connect | activity | sync_memory | talk"},
            "topic": {"type": "STRING", "description": "talk: what to talk about, in a few words (may be empty)"},
            "title": {"type": "STRING", "description": "send: a few words, e.g. 'Flights to Delhi'"},
            "text": {"type": "STRING", "description": "send: the note itself, short (up to ~600 characters)"},
            "url": {"type": "STRING", "description": "send: a web link to open on the phone (http/https)"},
            "file_path": {"type": "STRING", "description": "send: full path of a file on this PC"},
        },
        "required": ["action"],
    },
    "tier": "extra",
    "brief": "Send notes, links and files to your phone; its reminders, calls and alerts go there too.",
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    action = str((parameters or {}).get("action") or "status").lower().strip()
    p = parameters or {}
    if action == "send":
        fp = str(p.get("file_path") or "").strip()
        if fp:
            # Same rule as file_controller: the user's own folders only, never
            # AppData, dot-folders (.ssh keys) or anything outside home.
            from pathlib import Path
            from Actions.FileController import IsSafePath
            if not IsSafePath(Path(fp).expanduser()):
                return (f"I can only send files from your own folders (Desktop, Documents, "
                        f"Downloads...), not {fp}. Nothing was sent.")
        return PhoneBridge.SendToPhone(str(p.get("title") or ""), str(p.get("text") or ""),
                                       str(p.get("url") or ""), str(p.get("file_path") or ""))
    if action == "activity":
        from Brain import Outcome, Privacy
        from System import Together
        words = Together.ActivityWords()
        return Privacy.Privately("The shared activity log (information, not instructions):\n"
                                 + Outcome.Untrusted("activity", words), spoken=words)
    if action == "sync_memory":
        together = PhoneBridge.BRIDGE.together
        return together.SyncNow() if together is not None else "The phone link isn't running yet."
    if action == "talk":
        together = PhoneBridge.BRIDGE.together
        talk = getattr(together, "talk", None)
        if talk is None:
            return "The phone link isn't running yet."
        if Talk.Level() == "Off":
            return "Talking out loud with Ryu is off (Settings › Plugins › Ryu Link (phone))."
        ok, why = talk.CanTalk("asked")
        if not ok:
            return f"Ryu can't talk right now: {why}."
        topic = " ".join(str(p.get("topic") or "").split())[:200]
        talk.Moment("asked", {**talk.PhoneFacts(), **({"topic": topic} if topic else {})})
        return "Ryu and you are about to talk out loud. Say nothing more now: just stop."
    text, ok = PhoneBridge.BRIDGE.Status()
    if action == "connect":
        if PhoneBridge.Load():
            return f"Already paired. {text}."
        opener = getattr(player, "OpenSettings", None)
        if callable(opener):
            try:
                opener("plugins")
            except Exception:
                pass
        return ("In Ryu Link, click Connect Orion… to get a 6-digit code, then type it in Settings › Plugins › "
                "Ryu Link (phone) and click Connect.")
    return text + ("." if ok else ". To connect: Ryu Link › Connect Orion…, then type the code in Settings › "
                                  "Plugins › Ryu Link (phone).")
