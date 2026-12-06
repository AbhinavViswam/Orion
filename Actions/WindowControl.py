"""
ORION action — an application's windows, by its name: minimise, maximise,
restore, snap to a half, bring to the front, move to another monitor, list
what is open, the sound of one app, and closing everything but what the user
keeps. Ported from Mark-LVIII actions/window_control.py.

WHY THESE ARE NOT KEYBOARD SHORTCUTS
    computer_settings did "minimise" as Win+Down and "snap left" as Win+Left:
    a chord sent to whichever window had focus. While somebody is talking to
    Orion that is very often Orion — the same bug that once made "close the
    app" close the assistant itself. And "minimise Spotify" could not say WHICH
    window. So here the user names the application; its own windows are found
    (never Orion's), the change is made to those windows, and read back
    afterwards: a window that did not move is reported as not moved.

    With no application named, "this window" is the frontmost window that is
    NOT Orion's.

NEVER ORION'S OWN WINDOWS
    Interface/AppIdentity.OwnPids() (this process, what it started, its
    ancestors — the terminal it was started from — and their siblings), plus
    the console window this process is attached to (a classic console belongs
    to conhost.exe, which is none of those), are never a target. The desktop
    shell (taskbar, desktop) is not a target either.

WHERE IT WORKS
    Windows: all of it, through the window manager itself (any number of
    monitors; the invisible resize border Windows 10/11 adds is taken into
    account, so a half really is a half). Linux (X11): wmctrl + xdotool.
    macOS: System Events (minimise, maximise, halves, front). What a system
    cannot do is said, not pretended.
"""
from __future__ import annotations

import platform
import re
import shutil
import subprocess
import time
from typing import Optional

from Brain import Outcome
from Interface import AppIdentity

_OS = platform.system()
ACTIONS = ("list", "focus", "minimize", "maximize", "restore", "snap_left", "snap_right",
           "move_to_monitor", "volume", "close_others")
# Spellings a model or a person may use for the same action.
_SYNONYMS = {"minimise": "minimize", "maximise": "maximize", "front": "focus", "bring_to_front": "focus",
             "activate": "focus", "show": "focus", "unminimize": "restore", "left": "snap_left",
             "right": "snap_right", "move": "move_to_monitor", "monitor": "move_to_monitor",
             "app_volume": "volume", "close_all_except": "close_others", "close_everything_except": "close_others"}
# What each result is called when it is said (and what "not changed" reads as).
_STATES = ("minimized", "maximized", "restored", "brought to the front", "on the left half",
           "on the right half")
_SNAP_TOLERANCE = 8          # px: rounding, DPI and the frame margin's own rounding
APP_VOLUME_STEP = 10         # "turn Spotify down" with no amount


# ─────────────────────────────────────────────────────────────────────────────
#  Pure parts (tested in Tests/TestWindowControl.py)
# ─────────────────────────────────────────────────────────────────────────────
def NormaliseAction(action: str) -> str:
    a = re.sub(r"[\s\-]+", "_", str(action or "").strip().lower())
    return _SYNONYMS.get(a, a)


def PickMonitor(here: int, count: int, want) -> tuple[Optional[int], str]:
    """Which monitor (0-based) "next", "previous" or "2" means, from monitor
    `here` of `count` (numbered 1.. left to right). -> (index, "") or
    (None, why not). A monitor that does not exist is refused, not wrapped."""
    if count < 2:
        return None, "there is only one monitor"
    w = str(want if want is not None else "next").strip().lower()
    w = {"other": "next", "second": "2", "first": "1", "third": "3", "fourth": "4",
         "left": "previous", "right": "next", "prev": "previous", "last": str(count)}.get(w, w)
    w = re.sub(r"^(monitor|screen|display)\s*", "", w)
    if w in ("next", ""):
        return (here + 1) % count, ""
    if w == "previous":
        return (here - 1) % count, ""
    if w.isdigit():
        n = int(w)
        if 1 <= n <= count:
            return n - 1, ""
    return None, (f"there is no monitor '{want}' - this computer has {count}, "
                  f"numbered 1 to {count} from left to right")


def MonitorIndex(rect: tuple[int, int, int, int], monitors: list[tuple[int, int, int, int]]) -> int:
    """The monitor holding a window's centre (0 when it is on none of them)."""
    l, t, r, b = rect
    cx, cy = (l + r) // 2, (t + b) // 2
    for i, (ml, mt, mr, mb) in enumerate(monitors):
        if ml <= cx < mr and mt <= cy < mb:
            return i
    return 0


def MovedRect(win: tuple[int, int, int, int], src: tuple[int, int, int, int],
              dst: tuple[int, int, int, int]) -> tuple[int, int, int, int]:
    """(x, y, w, h): the same place on the other monitor's work area, scaled to
    its size, the window no bigger than that monitor and kept fully on it."""
    wl, wt, wr, wb = win
    sl, st, sr, sb = src
    tl, tt, tr, tb = dst
    fx = (wl - sl) / max(1, sr - sl)
    fy = (wt - st) / max(1, sb - st)
    w = min(wr - wl, tr - tl)
    h = min(wb - wt, tb - tt)
    x = max(tl, min(tl + int(fx * (tr - tl)), tr - w))
    y = max(tt, min(tt + int(fy * (tb - tt)), tb - h))
    return x, y, w, h


def SnapArea(work: tuple[int, int, int, int], side: str) -> tuple[int, int, int, int]:
    """The left or right half of a work area."""
    l, t, r, b = work
    mid = (l + r) // 2
    return (l, t, mid, b) if side == "snap_left" else (mid, t, r, b)


def SameArea(got, want, tolerance: int = _SNAP_TOLERANCE) -> bool:
    return all(abs(a - b) <= tolerance for a, b in zip(got, want))


def NotOurs(rows: list[dict], own_pids: set, own_hwnds: set = frozenset()) -> list[dict]:
    """Rows that belong to neither Orion's process tree nor its console."""
    return [r for r in rows if r.get("pid") not in own_pids and r.get("hwnd") not in own_hwnds]


def Label(row: dict) -> str:
    """What to call a window's program out loud: its own product name
    ("Microsoft Word"), unless that is a generic system label ("Microsoft
    Windows Operating System" for Notepad) - then the program file's name. A
    Store app's window belongs to ApplicationFrameHost, whose title is the
    app's own name ("Calculator"), so that is used there."""
    process = re.sub(r"\.exe$", "", str(row.get("process") or ""), flags=re.I)
    if AppIdentity.fold(process) == "applicationframehost":
        return str(row.get("title") or "").strip() or "a Store app"
    product = str(row.get("product") or "").strip()
    if not product or "operating system" in product.lower():
        return process or product or "the window"
    return product


def ParseKeep(keep) -> list[str]:
    """'Spotify and Chrome' / ['Spotify', 'Chrome'] -> ['Spotify', 'Chrome']."""
    if isinstance(keep, str):
        keep = re.split(r",|\band\b|&|\+", keep)
    return [str(k).strip() for k in (keep or []) if str(k).strip()]


def ToClose(rows: list[dict], keep: list[str], own_pids: set, own_hwnds: set = frozenset()) -> dict[str, list[dict]]:
    """{label: [rows]} for every open app that is not kept and not Orion's."""
    folded = [AppIdentity.fold(k) for k in keep if AppIdentity.fold(k)]
    out: dict[str, list[dict]] = {}
    for row in NotOurs(rows, own_pids, own_hwnds):
        label = Label(row)
        names = AppIdentity.fold(f"{label} {row.get('product', '')} {row.get('process', '')}")
        if any(k in names for k in folded):
            continue
        out.setdefault(label, []).append(row)
    return out


def AppVolumeTarget(value, current: Optional[int], step: int = APP_VOLUME_STEP) -> tuple[Optional[bool], Optional[int], str]:
    """What one app's sound should become. -> (mute, level, problem):
    'mute' / 'unmute', a level ('40', '40%'), or a step ('up', 'down',
    'down 20', '+20', '-20'). A level above zero unmutes, like the keys do."""
    v = str(value if value is not None else "").strip().lower()
    if v in ("mute", "off", "silence"):
        return True, None, ""
    if v in ("unmute", "on"):
        return False, None, ""
    m = re.fullmatch(r"(up|down|louder|quieter|softer|lower|higher|\+|-)\s*(?:by\s*)?(\d{1,3})?\s*%?", v)
    if m:
        amount = int(m.group(2)) if m.group(2) else step
        sign = 1 if m.group(1) in ("up", "louder", "higher", "+") else -1
        if current is None:
            return None, None, "the app's volume could not be read"
        level = max(0, min(100, current + sign * amount))
        return (False if level > 0 else None), level, ""
    m = re.fullmatch(r"(\d{1,3})(?:\.\d+)?\s*%?", v)
    if m:
        level = max(0, min(100, int(m.group(1))))
        return (False if level > 0 else None), level, ""
    return None, None, "what level (0-100), up, down, mute or unmute"


# ─────────────────────────────────────────────────────────────────────────────
#  Windows: the window manager itself
# ─────────────────────────────────────────────────────────────────────────────
if _OS == "Windows":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _dwm = ctypes.WinDLL("dwmapi")
    except OSError:
        _dwm = None
    _SW_MAXIMIZE, _SW_MINIMIZE, _SW_RESTORE = 3, 6, 9
    _SWP_NOZORDER, _SWP_NOACTIVATE = 0x0004, 0x0010
    _WM_CLOSE = 0x0010

    class _MONITORINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT), ("dwFlags", wintypes.DWORD)]

    _user32.MonitorFromWindow.restype = wintypes.HMONITOR
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MONITORINFO)]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetShellWindow.restype = wintypes.HWND
    _user32.FindWindowW.restype = wintypes.HWND
    _kernel32.GetConsoleWindow.restype = wintypes.HWND

_PRODUCT_NAMES: dict[str, str] = {}


def _PidOf(hwnd) -> int:
    pid = wintypes.DWORD(0)
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def _ShellPids() -> set[int]:
    """The processes drawing the desktop and the taskbar."""
    out = set()
    for hwnd in (_user32.GetShellWindow(), _user32.FindWindowW("Shell_TrayWnd", None)):
        if hwnd:
            pid = _PidOf(hwnd)
            if pid:
                out.add(pid)
    return out


def OwnWindows() -> tuple[set[int], set[int]]:
    """(pids, hwnds) that are Orion's: its process tree, and the console window
    it is attached to with that window's owner (conhost / OpenConsole)."""
    pids = set(AppIdentity.OwnPids())
    hwnds: set[int] = set()
    if _OS == "Windows":
        try:
            console = _kernel32.GetConsoleWindow()
            if console:
                hwnds.add(int(console))
                owner = _PidOf(console)
                if owner:
                    pids.add(owner)
        except Exception:
            pass
    return pids, hwnds


def _ProductName(exe_path: str) -> str:
    """What a program calls itself in its own file ("Opera GX Internet
    Browser"): the FileDescription of the executable's version information,
    else its ProductName. "" when it has none. Cached."""
    if not exe_path:
        return ""
    if exe_path in _PRODUCT_NAMES:
        return _PRODUCT_NAMES[exe_path]
    found = ""
    try:
        version = ctypes.WinDLL("version")
        size = version.GetFileVersionInfoSizeW(exe_path, None)
        if size:
            data = ctypes.create_string_buffer(size)
            if version.GetFileVersionInfoW(exe_path, 0, size, data):
                ptr, length = ctypes.c_void_p(), wintypes.UINT(0)
                pairs = []
                if version.VerQueryValueW(data, "\\VarFileInfo\\Translation",
                                          ctypes.byref(ptr), ctypes.byref(length)) and length.value >= 4:
                    words = (ctypes.c_ushort * (length.value // 2)).from_address(ptr.value)
                    pairs = [(words[i], words[i + 1]) for i in range(0, len(words) - 1, 2)]
                pairs += [(0x0409, 0x04B0), (0x0409, 0x04E4)]
                for lang, page in pairs:
                    for key in ("FileDescription", "ProductName"):
                        query = f"\\StringFileInfo\\{lang:04x}{page:04x}\\{key}"
                        if version.VerQueryValueW(data, query, ctypes.byref(ptr),
                                                  ctypes.byref(length)) and length.value:
                            found = ctypes.wstring_at(ptr.value, length.value).strip("\x00 ").strip()
                            if found:
                                break
                    if found:
                        break
    except Exception:
        found = ""
    _PRODUCT_NAMES[exe_path] = found
    return found


def TaskbarWindows() -> list[dict]:
    """The windows the taskbar shows, front to back - minimised ones too, the
    desktop shell left out. Each is {"hwnd", "pid", "process", "title",
    "product", "minimized"}. NOT filtered for Orion's own (NotOurs does that).
    Windows only; [] elsewhere. Never raises."""
    if _OS != "Windows":
        return []
    out: list[dict] = []
    try:
        import psutil
        GWL_EXSTYLE, WS_EX_TOOLWINDOW, WS_EX_APPWINDOW, GW_OWNER = -20, 0x80, 0x40000, 4
        shell = _ShellPids()
        order: list = []
        callback = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)

        def Visit(hwnd, _param):
            order.append(hwnd)
            return True

        _user32.EnumWindows(callback(Visit), 0)
        exes: dict[int, tuple[str, str]] = {}
        for hwnd in order:
            try:
                if not _user32.IsWindowVisible(hwnd):
                    continue
                ex = _user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
                owned = bool(_user32.GetWindow(hwnd, GW_OWNER))
                if (owned or ex & WS_EX_TOOLWINDOW) and not ex & WS_EX_APPWINDOW:
                    continue
                if _dwm is not None:
                    cloaked = wintypes.DWORD(0)
                    _dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
                    if cloaked.value:
                        continue                  # another virtual desktop, a suspended Store app
                length = _user32.GetWindowTextLengthW(hwnd)
                buf = ctypes.create_unicode_buffer(length + 1)
                _user32.GetWindowTextW(hwnd, buf, length + 1)
                title = buf.value or ""
                pid = _PidOf(hwnd)
                if not title.strip() or not pid or pid in shell:
                    continue
                if pid not in exes:
                    try:
                        proc = psutil.Process(pid)
                        exes[pid] = (proc.name(), proc.exe())
                    except Exception:
                        exes[pid] = ("", "")
                name, path = exes[pid]
                out.append({"hwnd": int(hwnd), "pid": pid, "process": name, "title": title,
                            "product": _ProductName(path), "minimized": bool(_user32.IsIconic(hwnd))})
            except Exception:
                continue
    except Exception as exc:
        print(f"[WindowControl] windows could not be listed: {exc}")
    return out


def WindowsOf(app: str) -> list[dict]:
    """The named application's windows, front to back, never Orion's. With no
    name, the frontmost window that is not Orion's. [] when none is open."""
    own_pids, own_hwnds = OwnWindows()
    rows = NotOurs(TaskbarWindows(), own_pids, own_hwnds)
    if not app:
        return rows[:1]
    pids = {m.pid for m in AppIdentity.running(app) if not m.is_self}
    out = [r for r in rows if r.get("pid") in pids]
    want = AppIdentity.fold(app)
    if not out and want:
        # A program whose process is not what people call it ("Word" is
        # WINWORD.EXE), a Store app (its window belongs to the frame host and is
        # titled with its name), or "minimise the YouTube window".
        out = [r for r in rows
               if want in AppIdentity.fold(Label(r))
               or want in AppIdentity.fold(str(r.get("product") or ""))
               or want in AppIdentity.fold(str(r.get("process") or ""))
               or want in AppIdentity.fold(str(r.get("title") or ""))]
    return out


def _Rect(hwnd) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def _FrameMargins(hwnd) -> tuple[int, int, int, int]:
    """The invisible border Windows 10/11 draws round a window (left, top,
    right, bottom): placing GetWindowRect where you want the window leaves a
    gap of ~7 px. The visible frame comes from DWM."""
    if _dwm is None:
        return 0, 0, 0, 0
    vis = wintypes.RECT()
    if _dwm.DwmGetWindowAttribute(hwnd, 9, ctypes.byref(vis), ctypes.sizeof(vis)) != 0:
        return 0, 0, 0, 0
    l, t, r, b = _Rect(hwnd)
    return vis.left - l, vis.top - t, r - vis.right, b - vis.bottom


def Monitors() -> list[tuple[int, int, int, int]]:
    """Work areas (without the taskbar) of every monitor, left to right."""
    if _OS != "Windows":
        return []
    found = []
    proc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HMONITOR, wintypes.HDC,
                              ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

    def Visit(hmon, _hdc, _rc, _p):
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if _user32.GetMonitorInfoW(hmon, ctypes.byref(info)):
            w = info.rcWork
            found.append((w.left, w.top, w.right, w.bottom))
        return True
    _user32.EnumDisplayMonitors(None, None, proc(Visit), 0)
    return sorted(found, key=lambda r: (r[0], r[1]))


def _WorkArea(hwnd) -> tuple[int, int, int, int]:
    info = _MONITORINFO()
    info.cbSize = ctypes.sizeof(_MONITORINFO)
    _user32.GetMonitorInfoW(_user32.MonitorFromWindow(hwnd, 2), ctypes.byref(info))
    w = info.rcWork
    return w.left, w.top, w.right, w.bottom


def _Place(hwnd, area: tuple[int, int, int, int]) -> None:
    """Put the window's VISIBLE frame exactly on `area`. A maximised or
    minimised window is restored first, and Windows animates that: a move sent
    during the animation is overwritten by it, so it waits, and places twice -
    the frame margins are only right once restored."""
    if _user32.IsZoomed(hwnd) or _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
        time.sleep(0.35)
    l, t, r, b = area
    for _ in range(2):
        ml, mt, mr, mb = _FrameMargins(hwnd)
        _user32.SetWindowPos(hwnd, None, l - ml, t - mt, (r - l) + ml + mr, (b - t) + mt + mb,
                             _SWP_NOZORDER | _SWP_NOACTIVATE)
        time.sleep(0.1)


def _WinDo(action: str, hwnd, monitor: str = "") -> tuple[bool, str]:
    """(it happened, what it is now). Always read back after the change."""
    if action == "minimize":
        _user32.ShowWindow(hwnd, _SW_MINIMIZE)
        time.sleep(0.25)
        return bool(_user32.IsIconic(hwnd)), "minimized"
    if action == "maximize":
        _user32.ShowWindow(hwnd, _SW_MAXIMIZE)
        time.sleep(0.25)
        return bool(_user32.IsZoomed(hwnd)), "maximized"
    if action == "restore":
        _user32.ShowWindow(hwnd, _SW_RESTORE)
        time.sleep(0.25)
        return not _user32.IsIconic(hwnd) and not _user32.IsZoomed(hwnd), "restored"
    if action == "focus":
        AppIdentity.RaiseHwnd(int(hwnd))
        time.sleep(0.25)
        return int(_user32.GetForegroundWindow() or 0) == int(hwnd), "brought to the front"
    if action in ("snap_left", "snap_right"):
        area = SnapArea(_WorkArea(hwnd), action)
        _Place(hwnd, area)
        time.sleep(0.25)
        ml, mt, mr, mb = _FrameMargins(hwnd)
        wl, wt, wr, wb = _Rect(hwnd)
        got = (wl + ml, wt + mt, wr - mr, wb - mb)
        return SameArea(got, area), "on the left half" if action == "snap_left" else "on the right half"
    if action == "move_to_monitor":
        monitors = Monitors()
        here = MonitorIndex(_Rect(hwnd), monitors)
        target, why = PickMonitor(here, len(monitors), monitor or "next")
        if target is None:
            return False, why
        if target == here:
            return True, f"already on monitor {here + 1}"
        was_max = bool(_user32.IsZoomed(hwnd))
        if was_max or _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, _SW_RESTORE)
            time.sleep(0.35)
        x, y, w, h = MovedRect(_Rect(hwnd), monitors[here], monitors[target])
        _user32.SetWindowPos(hwnd, None, x, y, w, h, _SWP_NOZORDER | _SWP_NOACTIVATE)
        if was_max:
            _user32.ShowWindow(hwnd, _SW_MAXIMIZE)
        time.sleep(0.3)
        return MonitorIndex(_Rect(hwnd), Monitors()) == target, f"on monitor {target + 1}"
    return False, f"no window action called {action!r}"


# ─────────────────────────────────────────────────────────────────────────────
#  Linux (X11): wmctrl / xdotool
# ─────────────────────────────────────────────────────────────────────────────
def _LinuxIds(app: str) -> list[str]:
    out = subprocess.run(["wmctrl", "-lp"], capture_output=True, text=True, timeout=5).stdout
    pids = {m.pid for m in AppIdentity.running(app) if not m.is_self} if app else set()
    own = AppIdentity.OwnPids()
    want = AppIdentity.fold(app)
    ids = []
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 3 or not parts[2].lstrip("-").isdigit():
            continue
        pid = int(parts[2])
        if pid in own:
            continue
        title = parts[4] if len(parts) > 4 else ""
        if not app or pid in pids or (want and want in AppIdentity.fold(title)):
            ids.append(parts[0])
    return ids


def _LinuxDo(action: str, wid: str) -> tuple[bool, str]:
    def Run(*a) -> bool:
        return subprocess.run(list(a), capture_output=True, timeout=5).returncode == 0
    if action == "minimize":
        return Run("xdotool", "windowminimize", wid), "minimized"
    if action == "maximize":
        return Run("wmctrl", "-i", "-r", wid, "-b", "add,maximized_vert,maximized_horz"), "maximized"
    if action == "restore":
        return Run("wmctrl", "-i", "-r", wid, "-b", "remove,maximized_vert,maximized_horz"), "restored"
    if action == "focus":
        return Run("wmctrl", "-i", "-a", wid), "brought to the front"
    if action in ("snap_left", "snap_right"):
        geo = subprocess.run(["xdotool", "getdisplaygeometry"], capture_output=True, text=True,
                             timeout=5).stdout.split()
        if len(geo) != 2:
            return False, "the screen size could not be read"
        w, h = int(geo[0]), int(geo[1])
        x = 0 if action == "snap_left" else w // 2
        Run("wmctrl", "-i", "-r", wid, "-b", "remove,maximized_vert,maximized_horz")
        return (Run("wmctrl", "-i", "-r", wid, "-e", f"0,{x},0,{w // 2},{h}"),
                "on the left half" if action == "snap_left" else "on the right half")
    return False, "moving a window to another monitor is not supported on this system yet"


# ─────────────────────────────────────────────────────────────────────────────
#  macOS: System Events
# ─────────────────────────────────────────────────────────────────────────────
def _MacDo(action: str, app: str) -> tuple[bool, str]:
    if not app:
        return False, "on macOS, say which application"
    name = app.replace('"', "")
    scripts = {
        "minimize": f'tell application "System Events" to set value of attribute "AXMinimized" '
                    f'of every window of process "{name}" to true',
        "restore": f'tell application "System Events" to set value of attribute "AXMinimized" '
                   f'of every window of process "{name}" to false',
        "focus": f'tell application "{name}" to activate',
        "maximize": 'tell application "Finder" to set b to bounds of window of desktop\n'
                    f'tell application "{name}" to set bounds of front window to b',
        "snap_left": 'tell application "Finder" to set b to bounds of window of desktop\n'
                     f'tell application "{name}" to set bounds of front window to '
                     '{item 1 of b, item 2 of b, (item 3 of b) div 2, item 4 of b}',
        "snap_right": 'tell application "Finder" to set b to bounds of window of desktop\n'
                      f'tell application "{name}" to set bounds of front window to '
                      '{(item 3 of b) div 2, item 2 of b, item 3 of b, item 4 of b}',
    }
    if action not in scripts:
        return False, "moving a window to another monitor is not supported on macOS yet"
    ok = subprocess.run(["osascript", "-e", scripts[action]], capture_output=True,
                        timeout=10).returncode == 0
    return ok, {"minimize": "minimized", "restore": "restored", "focus": "brought to the front",
                "maximize": "maximized", "snap_left": "on the left half",
                "snap_right": "on the right half"}[action]


# ─────────────────────────────────────────────────────────────────────────────
#  One app's sound (Windows)
# ─────────────────────────────────────────────────────────────────────────────
def _AppVolume(app: str, value) -> str:
    if _OS != "Windows":
        return Outcome.failed("window_control", "one app's own volume can be set on Windows only; "
                                                "computer_settings sets the whole computer's")
    if not app:
        return Outcome.ask("window_control", "which app's sound?")
    import comtypes
    from pycaw.pycaw import AudioUtilities
    try:
        comtypes.CoInitialize()           # tools run on worker threads; COM is per thread
    except OSError:
        pass
    pids = {m.pid for m in AppIdentity.running(app) if not m.is_self}
    own = AppIdentity.OwnPids()
    want = AppIdentity.fold(app)
    sessions = []
    for s in AudioUtilities.GetAllSessions():
        try:
            proc = s.Process
            if proc is None or proc.pid in own:
                continue
            if proc.pid in pids or (want and want in AppIdentity.fold(proc.name())):
                sessions.append(s)
        except Exception:
            continue
    if not sessions:
        return Outcome.failed("window_control", f"{app} is not playing any sound right now, so it "
                                                f"has no volume of its own to set", app=app)
    first = sessions[0].SimpleAudioVolume
    current = round(first.GetMasterVolume() * 100)
    mute, level, problem = AppVolumeTarget(value, current)
    if problem:
        return Outcome.ask("window_control", problem, app=app)
    for s in sessions:
        vol = s.SimpleAudioVolume
        if level is not None:
            vol.SetMasterVolume(level / 100.0, None)
        if mute is not None:
            vol.SetMute(int(mute), None)
    time.sleep(0.1)
    now_level = round(first.GetMasterVolume() * 100)
    now_muted = bool(first.GetMute())
    ok = (level is None or abs(now_level - level) <= 1) and (mute is None or now_muted == mute)
    if not ok:
        return Outcome.unverified("window_control", f"{app}'s sound still reads {now_level}%"
                                  f"{' (muted)' if now_muted else ''}", app=app)
    return Outcome.done("window_control", app=app, volume=now_level, muted=now_muted,
                        was=current, verified=True)


# ─────────────────────────────────────────────────────────────────────────────
#  Closing all but what the user keeps (Windows)
# ─────────────────────────────────────────────────────────────────────────────
def _CloseRows(groups: dict[str, list[dict]], wait_s: float = 8.0) -> str:
    """Ask each window to close, the way its X button does (WM_CLOSE: an app
    with unsaved work asks to save instead of losing it), then read back which
    windows are really gone. Never a kill. Runs after the user confirmed."""
    own_pids, own_hwnds = OwnWindows()
    asked: dict[str, list[int]] = {}
    for label, rows in groups.items():
        for row in rows:
            hwnd = int(row["hwnd"])
            # Checked again now: the window may have gone, or its handle been
            # reused by something else (Orion's own, at worst) since the list was shown.
            if not _user32.IsWindow(hwnd) or _PidOf(hwnd) != row.get("pid"):
                continue
            if row.get("pid") in own_pids or hwnd in own_hwnds:
                continue
            _user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)
            asked.setdefault(label, []).append(hwnd)
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if all(not _user32.IsWindow(h) or not _user32.IsWindowVisible(h)
               for hs in asked.values() for h in hs):
            break
        time.sleep(0.2)
    closed, still = [], []
    for label, hs in asked.items():
        if all(not _user32.IsWindow(h) or not _user32.IsWindowVisible(h) for h in hs):
            closed.append(label)
        else:
            still.append(label)
    text = f"Closed: {', '.join(closed) or 'nothing'}."
    if still:
        text += (f" Still open (probably asking to save changes): {', '.join(still)}.")
    return text


def _CloseOthers(keep: list[str]) -> str:
    """Every open app except the ones named (and Orion, and the desktop): put on
    screen to confirm first - closing many programs on a misheard word is not
    something to do unasked - then closed politely one by one."""
    if _OS != "Windows":
        return Outcome.failed("window_control", "closing everything else is supported on Windows only")
    from Brain import Confirm
    own_pids, own_hwnds = OwnWindows()
    groups = ToClose(TaskbarWindows(), keep, own_pids, own_hwnds)
    if not groups:
        return Outcome.done("window_control", closed="nothing - no other apps are open",
                            kept=", ".join(keep) or "nothing")
    if Confirm.PendingTitle():
        return Outcome.ask("window_control", "there is already a confirmation waiting on screen - "
                                             "the user has to answer that one first")
    listed = ", ".join(sorted(groups))
    return Confirm.request(key="close_others", title=f"Close {len(groups)} apps",
                           detail=f"{listed} (kept open: {', '.join(keep) or 'nothing'}). "
                                  f"Each is asked to close, so unsaved work can be saved.",
                           run=lambda g=groups: _CloseRows(g))


# ─────────────────────────────────────────────────────────────────────────────
#  The tool
# ─────────────────────────────────────────────────────────────────────────────
def window_control(parameters: dict = None, player=None, **_ignored) -> str:
    p = parameters or {}
    action = NormaliseAction(p.get("action"))
    app = str(p.get("app") or p.get("app_name") or "").strip()
    if action not in ACTIONS:
        return Outcome.failed("window_control", f"there is no action {action or '(empty)'!r}",
                              valid_actions=", ".join(ACTIONS))
    try:
        if action == "volume":
            return _AppVolume(app, p.get("value"))
        if action == "close_others":
            return _CloseOthers(ParseKeep(p.get("keep") or p.get("value") or []))
        if action == "list":
            if _OS != "Windows":
                return Outcome.failed("window_control", "listing windows is supported on Windows only")
            own_pids, own_hwnds = OwnWindows()
            rows = NotOurs(TaskbarWindows(), own_pids, own_hwnds)
            names = list(dict.fromkeys(f"{Label(r)}{' (minimized)' if r.get('minimized') else ''}"
                                       for r in rows))
            return Outcome.done("window_control", open=", ".join(names[:20]) or "nothing",
                                windows=len(rows))
        if _OS == "Darwin":
            ok, said = _MacDo(action, app)
            return (Outcome.unverified("window_control", "macOS accepted it but it cannot be read back",
                                       app=app, now=said) if ok
                    else Outcome.failed("window_control", said, app=app))
        if _OS == "Linux":
            if not (shutil.which("wmctrl") and shutil.which("xdotool")):
                return Outcome.failed("window_control", "this needs wmctrl and xdotool installed "
                                                        "(sudo apt install wmctrl xdotool)")
            ids = _LinuxIds(app)
            if not ids:
                return Outcome.failed("window_control", f"no open window of {app or 'any app'} was found",
                                      app=app)
            ok, said = _LinuxDo(action, ids[0])
            return (Outcome.unverified("window_control", "the window manager accepted it but it was "
                                       "not read back", app=app, now=said) if ok
                    else Outcome.failed("window_control", said, app=app))

        rows = WindowsOf(app)
        if not rows:
            return Outcome.failed("window_control",
                                  f"{app} has no open window" if app else
                                  "there is no window to act on (Orion's own are never touched)", app=app)
        done, failed = [], []
        # Minimise / maximise / restore act on every window of the app the user
        # named; the rest on its front window.
        targets = rows if action in ("minimize", "maximize", "restore") and app else rows[:1]
        for row in targets:
            ok, said = _WinDo(action, row["hwnd"], str(p.get("monitor") or p.get("value") or ""))
            (done if ok else failed).append(said)
        who = Label(rows[0])
        if done and not failed:
            return Outcome.done("window_control", app=who, now=done[0], windows=len(done), verified=True)
        if done:
            return Outcome.unverified("window_control", f"{len(done)} of {len(targets)} windows are "
                                      f"{done[0]}; the others did not change", app=who)
        reason = failed[0]
        if reason in _STATES:
            reason = f"{who} is not {reason} - the window did not change"
        return Outcome.failed("window_control", reason, app=who)
    except Exception as e:                                          # noqa: BLE001
        return Outcome.failed("window_control", f"{type(e).__name__}: {e}", app=app)


TOOL = {
    "name": "window_control",
    "description": (
        "An application's WINDOWS, by the app's name: minimize, maximize, restore, "
        "snap_left / snap_right (half the screen), focus (bring to the front), "
        "move_to_monitor (monitor: 'next', 'previous' or a number, left to right), "
        "list (what is open). Also volume: ONE app's own sound (value 0-100, 'up', 'down', "
        "'down 20', 'mute', 'unmute') - 'turn Spotify down', 'mute Discord'; the whole "
        "computer's volume is computer_settings. And close_others: close every open app "
        "except those in 'keep' ('close everything except Spotify') - it puts the list on "
        "the user's screen to confirm first; never claim it is done before they press it. "
        "Put the app in 'app' as the user said it; leave it out for 'this window' (the "
        "frontmost window that is not Orion's). Use this - not keyboard shortcuts - for any "
        "window request. Opening an app is open_app; closing ONE app is computer_control "
        "action='close_app'. 'done' was checked on screen; 'failed' means it did not "
        "happen - say so."
    ),
    "brief": ("Windows of a named app: minimize, maximize, restore, snap left/right, focus, move to "
              "another monitor, list; one app's volume; close everything except some apps."),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": list(ACTIONS), "description": " | ".join(ACTIONS)},
            "app": {"type": "STRING", "description": "The application, as the user named it. "
                                                     "Leave out for 'this window'."},
            "monitor": {"type": "STRING", "description": "For move_to_monitor: next | previous | 1, 2, 3..."},
            "value": {"type": "STRING", "description": "For volume: 0-100, up, down, 'down 20', mute or unmute"},
            "keep": {"type": "ARRAY", "items": {"type": "STRING"},
                     "description": "For close_others: the apps to keep open"},
        },
        "required": ["action"],
    },
    "handler": window_control,
}
