"""
System/Protocols.py: protocols, Orion's side. A protocol is a name and its steps, run at once when the user says
it ("protocol black", "code black") with no model in between; "protocol black off" puts back what it changed.

One list with Ryu on the phone (2026-11-29). The same JSON in three places, so change all three together:
  Ryu    app/src/main/java/com/jarvis/android/protocols/Protocol.kt
  Link   pc-link/jarvis_link.py  (clean_protocols, PROTOCOL_ACTIONS)
  Orion  here

  {"id", "name", "steps": [{"do", "value"?, "text"?, "on": both|phone|pc}], "both", "updated" (epoch ms), "deleted"}

Each step says where it runs. With "both" on, running it here tells the phone to do its share too
(event protocol_run), and the other way round. The list syncs as protocols_sync (System/Together.py): sent when
the phone is first seen and after each edit here; one that comes in is merged, the newest edit of each winning.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from typing import Callable, Optional

from Brain.Settings import CONFIG_DIR

FILE = CONFIG_DIR / "Protocols.json"
PLUGIN_NAME = "protocols"

BOTH, PHONE, PC = "both", "phone", "pc"
WHERE = (BOTH, PHONE, PC)
MAX_STEPS = 20
MAX_NAME = 40
MAX_TEXT = 300
MAX_WAIT_S = 300
MAX_FOCUS_MIN = 480
TOMBSTONE_MS = 90 * 24 * 3600 * 1000

SHARED = ("volume", "mute", "unmute", "dnd_on", "dnd_off",
          "media_play", "media_pause", "media_next", "media_previous", "open_app", "say", "wait")
PHONE_ONLY = ("ringer_silent", "ringer_vibrate", "ringer_normal", "flashlight_on", "flashlight_off",
              "brightness", "focus", "notify")
PC_ONLY = ("lock", "show_desktop", "close_app", "open_url")
ACTIONS = SHARED + PHONE_ONLY + PC_ONLY

LABELS = {
    "volume": "Volume", "mute": "Mute", "unmute": "Unmute", "dnd_on": "Do Not Disturb on",
    "dnd_off": "Do Not Disturb off", "media_play": "Play music", "media_pause": "Pause music",
    "media_next": "Next track", "media_previous": "Previous track", "open_app": "Open app", "say": "Say",
    "wait": "Wait", "ringer_silent": "Silent", "ringer_vibrate": "Vibrate", "ringer_normal": "Ringer on",
    "flashlight_on": "Flashlight on", "flashlight_off": "Flashlight off", "brightness": "Brightness",
    "focus": "Focus", "notify": "Note", "lock": "Lock the PC", "show_desktop": "Show desktop",
    "close_app": "Close app", "open_url": "Open link",
}

WHERE_LABELS = {BOTH: "Both", PHONE: "Phone", PC: "PC"}

_lock = threading.RLock()
_listeners: list[Callable[[], None]] = []     # told after each edit made here (Together sends it to the phone)


# ── rules (the same as Protocols in Protocol.kt) ────────────────────────────

def Range(action: str) -> Optional[tuple[int, int]]:
    return {"volume": (0, 100), "brightness": (0, 100), "wait": (1, MAX_WAIT_S), "focus": (0, MAX_FOCUS_MIN)}.get(action)


def NeedsText(action: str) -> bool:
    return action in ("say", "open_app", "close_app", "open_url", "notify")


def DefaultOn(action: str) -> str:
    return PHONE if action in PHONE_ONLY else PC if action in PC_ONLY else BOTH


def RunsOn(step: dict, device: str) -> bool:
    on, action = step.get("on", BOTH), step.get("do")
    if on not in (BOTH, device):
        return False
    if device == PC:
        return action in SHARED or action in PC_ONLY
    if device == PHONE:
        return action in SHARED or action in PHONE_ONLY
    return False


_KEYWORDS = ("protocol", "code", "cod")      # "COD": the user's own word (2026-12-01)


def CleanName(raw: str) -> str:
    """Without "protocol" or "code" round it: "Code Black" is "Black"."""
    words = [w for w in re.sub(r"\s+", " ", str(raw or "").strip()).split(" ") if w]
    if len(words) > 1 and words[0].lower() in _KEYWORDS:
        words = words[1:]
    if len(words) > 1 and words[-1].lower() in _KEYWORDS:
        words = words[:-1]
    return " ".join(words)[:MAX_NAME].strip()


def Norm(s: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w]+|_", " ", str(s or "").lower())).strip()


def Title(p: dict) -> str:
    return f"Protocol {p.get('name', '')}"


def Problem(p: dict, others: list[dict] = ()) -> Optional[str]:
    name = CleanName(p.get("name", ""))
    if not name:
        return "It needs a name."
    if not Norm(name):
        return "The name needs letters or numbers."
    if any(not o.get("deleted") and o.get("id") != p.get("id") and Norm(o.get("name")) == Norm(name) for o in others):
        return f"There's already a protocol called {name}."
    steps = p.get("steps") or []
    if not steps:
        return "It needs at least one step."
    if len(steps) > MAX_STEPS:
        return f"At most {MAX_STEPS} steps."
    for s in steps:
        a = s.get("do")
        if a not in ACTIONS:
            return f'"{a}" isn\'t a step a protocol can do.'
        if s.get("on", BOTH) not in WHERE:
            return "A step runs on the phone, the PC or both."
        r = Range(a)
        if r:
            try:
                v = int(s.get("value"))
            except (TypeError, ValueError):
                v = -1
            if not r[0] <= v <= r[1]:
                return f"{LABELS[a]}: {r[0]} to {r[1]}."
        if NeedsText(a) and not str(s.get("text") or "").strip():
            return f"{LABELS[a]} needs its words."
        if len(str(s.get("text") or "")) > MAX_TEXT:
            return f"A step's words are at most {MAX_TEXT} characters."
    return None


_ON_VERBS = ("turn on", "switch on", "kick off", "run", "start", "activate", "engage", "initiate", "begin",
             "execute", "enable", "launch", "do", "go", "go to", "trigger")
_OFF_VERBS = ("turn off", "switch off", "end", "stop", "cancel", "disengage", "deactivate", "disable", "undo",
              "exit", "finish", "release", "lift")
_OFF_AFTER = ("off", "over", "end", "ended", "done", "stop", "cancel", "disengage", "deactivate")
_LEAD = ("hey", "ok", "okay", "ryu", "orion", "please", "now", "and")
_TAIL = ("please", "now", "thanks", "thank you")


def Match(text: str, protocols: list[dict], names: tuple[str, ...] = ()) -> Optional[tuple[dict, bool]]:
    """(protocol, off) for what `text` says to run or end, or None. Strict: after "please", a verb and the
    assistant's name, what's left must be "protocol NAME", "code NAME" or "NAME protocol", nothing else."""
    live = [p for p in protocols if not p.get("deleted") and p.get("steps") and Norm(p.get("name"))]
    if not live:
        return None
    t = " " + Norm(text) + " "
    if not t.strip() or len(t.split()) > 10:
        return None
    lead = list(_LEAD) + [Norm(n) for n in names if Norm(n)]

    def StripLead() -> bool:
        nonlocal t
        for w in lead:
            if t.startswith(f" {w} "):
                t = t[len(w) + 1:]
                return True
        return False

    def StripTail() -> bool:
        nonlocal t
        for w in list(_TAIL) + lead:
            if t.endswith(f" {w} "):
                t = t[:-(len(w) + 1)]
                return True
        return False

    for _ in range(4):
        StripLead() or StripTail()
    off = False
    for v in _OFF_VERBS:
        if t.startswith(f" {v} "):
            t, off = t[len(v) + 1:], True
            break
    if not off:
        for v in _ON_VERBS:
            if t.startswith(f" {v} "):
                t = t[len(v) + 1:]
                break
    if t.startswith(" the "):
        t = t[4:]
    ordered = sorted(live, key=lambda p: -len(Norm(p.get("name"))))

    def Find(core: str) -> Optional[dict]:
        for p in ordered:
            n = Norm(CleanName(p.get("name")))
            if core in (f"protocol {n}", f"code {n}", f"cod {n}", f"{n} protocol", f"{n} code", f"{n} cod"):
                return p
        return None

    hit = Find(t.strip())
    if hit:
        return hit, off
    for v in _OFF_AFTER:
        if t.endswith(f" {v} "):
            hit = Find(t[:-(len(v) + 1)].strip())
            if hit:
                return hit, True
    return None


def Canonical(p: dict) -> str:
    """The same text as Protocols.canonical in Protocol.kt, for ties only."""
    def V(x):
        return "" if x is None else str(x)
    steps = ";".join(f"{s.get('do')},{V(s.get('value'))},{V(s.get('text'))},{s.get('on', BOTH)}" for s in p.get("steps") or [])
    return f"{p.get('name', '')}|{'true' if p.get('both', True) else 'false'}|{'true' if p.get('deleted') else 'false'}|{steps}"


def MergeLists(mine: list[dict], theirs: list[dict], now_ms: int) -> tuple[list[dict], bool, bool]:
    """(merged, changed_here, theirs_behind): per id the newer edit wins, a tie the same way as on the phone."""
    by_id: dict[str, dict] = {p["id"]: p for p in mine}
    for t in theirs:
        m = by_id.get(t["id"])
        if m is None or t["updated"] > m["updated"] or (t["updated"] == m["updated"] and Canonical(t) > Canonical(m)):
            by_id[t["id"]] = t

    def Fresh(lst):
        return sorted((p for p in lst if not (p.get("deleted") and now_ms - p["updated"] > TOMBSTONE_MS)),
                      key=lambda p: p["id"])
    merged = Fresh(by_id.values())
    return merged, Fresh(mine) != merged, Fresh(theirs) != merged


def Clean(p) -> Optional[dict]:
    """One protocol as kept, from a file, the phone or the brain; None when it isn't one."""
    if not isinstance(p, dict) or not str(p.get("id") or "").strip():
        return None
    steps = []
    for s in (p.get("steps") if isinstance(p.get("steps"), list) else [])[:MAX_STEPS]:
        if not isinstance(s, dict) or s.get("do") not in ACTIONS:
            continue
        one = {"do": s["do"], "on": s.get("on") if s.get("on") in WHERE else DefaultOn(s["do"])}
        if s.get("value") is not None:
            try:
                one["value"] = int(s["value"])
            except (TypeError, ValueError):
                pass
        if s.get("text"):
            one["text"] = str(s["text"])[:MAX_TEXT]
        steps.append(one)
    try:
        updated = int(p.get("updated") or 0)
    except (TypeError, ValueError):
        updated = 0
    return {"id": str(p["id"])[:12], "name": CleanName(p.get("name", "")), "steps": steps,
            "both": bool(p.get("both", True)), "updated": updated, "deleted": bool(p.get("deleted"))}


def Describe(s_or_p: dict) -> str:
    if "steps" in s_or_p:
        p = s_or_p
        return (Title(p) + ": " + ", ".join(f"{Describe(s)} ({s.get('on', BOTH)})" for s in p.get("steps") or [])
                + ("" if p.get("both", True) else " — this device only") + ".")
    s = s_or_p
    a, v, txt = s.get("do"), s.get("value"), s.get("text") or ""
    if a in ("volume", "brightness"):
        return f"{LABELS[a]} {v or 0}%"
    if a == "wait":
        return f"Wait {v or 0} s"
    if a == "focus":
        return "End focus" if not v else f"Focus {v} min"
    if a in ("say", "notify"):
        return f"{LABELS[a]} “{txt}”"
    if a in ("open_app", "close_app", "open_url"):
        return f"{LABELS[a]} {txt}"
    return LABELS.get(a, str(a))


# ── the list on disk ────────────────────────────────────────────────────────

def NowMs() -> int:
    return int(time.time() * 1000)


def Everything() -> list[dict]:
    """Every protocol and tombstone."""
    with _lock:
        try:
            raw = json.loads(FILE.read_text("utf-8"))
        except Exception:
            raw = []
    return [c for c in (Clean(p) for p in (raw if isinstance(raw, list) else [])) if c]


def All() -> list[dict]:
    """The live ones."""
    return [p for p in Everything() if not p["deleted"]]


def _Write(lst: list[dict]) -> None:
    with _lock:
        FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(lst, indent=2, ensure_ascii=False), "utf-8")
        tmp.replace(FILE)


def OnEdit(fn: Callable[[], None]) -> None:
    _listeners.append(fn)


def _Edited() -> None:
    for fn in list(_listeners):
        try:
            fn()
        except Exception as e:
            print(f"[Protocols] edit listener failed: {e}")


def NewId() -> str:
    return uuid.uuid4().hex[:10]


def Save(p: dict) -> dict:
    """Adds or replaces `p` (by id), stamped now. Returns it as saved."""
    with _lock:
        lst = Everything()
        before = next((o["updated"] for o in lst if o["id"] == p.get("id")), 0)
        saved = Clean({**p, "id": p.get("id") or NewId(), "deleted": False, "updated": max(NowMs(), before + 1)})
        _Write([o for o in lst if o["id"] != saved["id"]] + [saved])
    _Edited()
    return saved


def Delete(pid: str) -> bool:
    with _lock:
        lst = Everything()
        old = next((o for o in lst if o["id"] == pid and not o["deleted"]), None)
        if old is None:
            return False
        gone = {**old, "steps": [], "deleted": True, "updated": max(NowMs(), old["updated"] + 1)}
        _Write([gone if o["id"] == pid else o for o in lst])
    _Edited()
    return True


def Merge(theirs: list) -> tuple[int, bool]:
    """The phone's list, merged in: (how many changed here, whether the phone's was behind)."""
    incoming = [c for c in (Clean(p) for p in (theirs if isinstance(theirs, list) else [])) if c]
    with _lock:
        mine = Everything()
        merged, changed, behind = MergeLists(mine, incoming, NowMs())
        if changed:
            _Write(merged)
    n = sum(1 for p in merged if p not in mine) if changed else 0
    return n, behind


def Find(name: str, pid: str = "") -> Optional[dict]:
    lst = All()
    if pid:
        hit = next((p for p in lst if p["id"] == pid), None)
        if hit:
            return hit
    q = Norm(CleanName(name))
    if not q:
        return lst[0] if len(lst) == 1 else None
    hit = next((p for p in lst if Norm(p["name"]) == q), None)
    if hit:
        return hit
    near = [p for p in lst if q in Norm(p["name"])]
    return near[0] if len(near) == 1 else None


def PluginOn() -> bool:
    try:
        from Brain.Settings import GetPluginEnabled
        return GetPluginEnabled(PLUGIN_NAME)
    except Exception:
        return True


# ── running one on the PC ───────────────────────────────────────────────────

_undo: dict[str, list[Callable[[], None]]] = {}   # what the last run of each changed, to put back
_tell_phone: Optional[Callable[[dict, bool], None]] = None   # set by Together: (protocol, off) to the phone


def SetPhone(fn: Optional[Callable[[dict, bool], None]]) -> None:
    global _tell_phone
    _tell_phone = fn


def Run(p: dict, from_phone: bool = False, after_s: float = 1.2) -> str:
    """Runs `p`'s PC steps on a thread, `after_s` later (time for the reply to be said before a mute), and tells
    the phone with "both". Returns the line to answer with."""
    mine = [s for s in p.get("steps") or [] if RunsOn(s, PC)]
    phone_too = p.get("both", True) and not from_phone and any(RunsOn(s, PHONE) for s in p.get("steps") or [])
    if phone_too and _tell_phone:
        try:
            _tell_phone(p, False)
        except Exception as e:
            print(f"[Protocols] couldn't tell the phone: {e}")
    if mine:
        threading.Thread(target=_Steps, args=(p, mine, 0 if from_phone else after_s), name="Protocol", daemon=True).start()
    if not mine and phone_too:
        return f"{Title(p)} sent to your phone."
    if not mine:
        return f"{Title(p)} has nothing to do on the PC."
    return f"{Title(p)} engaged."


def Off(p: dict, from_phone: bool = False) -> str:
    if p.get("both", True) and not from_phone and _tell_phone:
        try:
            _tell_phone(p, True)
        except Exception as e:
            print(f"[Protocols] couldn't tell the phone: {e}")
    with _lock:
        back = _undo.pop(p["id"], [])
    for fn in reversed(back):
        try:
            fn()
        except Exception as e:
            print(f"[Protocols] couldn't put something back: {e}")
    if not back:
        return f"{Title(p)} off. There was nothing on the PC to put back" + ("; your phone was told too." if p.get("both", True) else ".")
    return f"{Title(p)} off. Settings put back."


def _Steps(p: dict, steps: list[dict], after_s: float) -> None:
    if after_s:
        time.sleep(after_s)
    changed: list[Callable[[], None]] = []
    for s in steps:
        try:
            undo = _Step(s)
            if undo:
                changed.append(undo)
        except Exception as e:
            print(f"[Protocols] {s.get('do')} failed: {e}")
    if changed:
        with _lock:
            _undo[p["id"]] = changed


def _Step(s: dict) -> Optional[Callable[[], None]]:
    """One step on the PC; what puts it back, if anything."""
    from Actions import ComputerSettings as CS
    a, v, txt = s.get("do"), s.get("value"), str(s.get("text") or "")
    if a == "volume":
        before = CS.VolumeGet()
        CS.VolumeSet(int(v or 0))
        return (lambda: CS.VolumeSet(before)) if before is not None else None
    if a in ("mute", "unmute"):
        before = CS.MuteGet()
        CS.MuteSet(a == "mute")
        return (lambda: CS.MuteSet(before)) if before is not None else None
    if a in ("dnd_on", "dnd_off"):
        before = ToastsOn()
        SetToasts(a == "dnd_off")
        return (lambda: SetToasts(before)) if before is not None else None
    if a in ("media_play", "media_pause", "media_next", "media_previous"):
        CS.PressKey({"media_next": "nexttrack", "media_previous": "prevtrack"}.get(a, "playpause"))
        return None
    if a == "open_app":
        from Actions.OpenApp import LaunchWindows
        LaunchWindows(txt)
        return None
    if a == "close_app":
        from Actions.ComputerControl import CloseApp
        CloseApp(txt)
        return None
    if a == "open_url":
        url = txt if re.match(r"^https?://", txt, re.I) else "https://" + txt
        import webbrowser
        webbrowser.open(url)
        return None
    if a == "say":
        from Brain import Privacy
        Privacy.SayPrivately(txt)
        return None
    if a == "wait":
        time.sleep(max(1, min(int(v or 1), MAX_WAIT_S)))
        return None
    if a == "show_desktop":
        CS.ShowDesktop()
        return None
    if a == "lock":
        try:
            import ctypes
            ctypes.windll.user32.LockWorkStation()     # Win+L sent by pyautogui is often blocked
        except Exception:
            CS.LockScreen()
        return None
    return None


# Windows notifications on/off, for "Do Not Disturb" on the PC: the two switches Settings › Notifications uses.
_PUSH = r"Software\Microsoft\Windows\CurrentVersion\PushNotifications"
_NOTIF = r"Software\Microsoft\Windows\CurrentVersion\Notifications\Settings"


def ToastsOn() -> Optional[bool]:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _PUSH) as k:
            return bool(winreg.QueryValueEx(k, "ToastEnabled")[0])
    except FileNotFoundError:
        return True
    except Exception:
        return None


def SetToasts(on: bool) -> None:
    try:
        import winreg
        for path, name in ((_PUSH, "ToastEnabled"), (_NOTIF, "NOC_GLOBAL_SETTING_TOASTS_ENABLED")):
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as k:
                winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, 1 if on else 0)
    except Exception as e:
        print(f"[Protocols] notifications switch failed: {e}")
