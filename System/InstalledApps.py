"""The programs this computer can start, as the computer itself lists them.
Ported from Mark-LVIII core/installed_apps.py; used by Actions/OpenApp.py.

WHY THIS EXISTS
    Starting a program by a name used to end, when nothing else knew the name,
    in the desktop's search box: type the name, press Enter. When the search had
    no program by that name its first answer was a WEB search, and Enter opened
    the browser on "calculatorapp.exe location". The search box cannot say "I
    have nothing"; a list can.

WHERE THE LIST COMES FROM - the system's own, in the user's own language
    Windows   the Start menu's apps (Get-StartApps: every desktop and Store app,
              with its display name in the UI language and an AppID that does
              not change with the language), plus shortcuts on the desktop.
    macOS     the .app bundles in the Applications folders.
    Linux     the .desktop entries (Name, every translated Name[xx], the file
              id and the command), in the freedesktop spec's order.

HOW A NAME IS MATCHED - by shape, never by a list of words
    A program has several names: the one on screen ("Hesap Makinesi" on a
    Turkish Windows), the one a model writes ("Calculator", "CalculatorApp.exe")
    and its identity ("Microsoft.WindowsCalculator"). All are folded
    (AppIdentity.fold) and compared as: the same name; the same identity token;
    every word of one inside the other; or a long shared run of letters. The
    best wins; nothing that only shares a few letters does.

    A name the list does not have in any spelling - said in another language
    than the system's ("Taschenrechner" on an English Windows), or a
    description - is matched BY MEANING (FindByMeaning): a small model reads
    the system's own list and must pick one of ITS names, so nothing is invented.
"""
from __future__ import annotations

import difflib
import glob
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

from Interface.AppIdentity import fold

_OS = platform.system()

CACHE_S = 600                 # the list is read again after this long, or on a miss
MIN_SHARED = 5                # letters a shared run needs before it counts
SHARED_RATIO = 0.75           # ...and the share of the shorter name it must cover
GOOD_ENOUGH = 60              # a score below this is "no such program"
NAMES_SHOWN = 400             # names a model is shown when matching by meaning


@dataclass
class App:
    name: str                 # as the system shows it, in its language
    launch: str               # what starts it (AppID, a path, a desktop id)
    kind: str                 # "appid" | "path" | "desktop" | "bundle"
    ids: list[str] = field(default_factory=list)   # language-free identity parts
    path: str = ""            # Linux: the .desktop file itself


_lock = threading.Lock()
_cache: tuple[float, list[App]] = (0.0, [])
# Tests replace the reader or the model.
Reader: Optional[Callable[[], list[App]]] = None


# ── reading the list ─────────────────────────────────────────────────────────
def IdsOf(text: str) -> list[str]:
    """Identity parts of an AppID, a path or a command: the words between
    punctuation, folded, without the noise (GUIDs, hashes, "exe", versions)."""
    parts = []
    for raw in re.split(r"[\W_]+", text or ""):      # "_" glues a name to a package hash
        part = fold(raw)
        if len(part) < 3 or part.isdigit() or part in ("exe", "app", "lnk", "desktop"):
            continue
        if re.fullmatch(r"[0-9a-f]{8,}", part) or (sum(c.isdigit() for c in part) >= 3 and len(part) >= 8):
            continue                      # a GUID piece or a package hash
        parts.append(part)
    return parts


def _WindowsFolder(csidl: int) -> str:
    try:
        import ctypes
        from ctypes import wintypes
        buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
        if ctypes.windll.shell32.SHGetFolderPathW(None, csidl, None, 0, buf) == 0:
            return buf.value
    except Exception:
        pass
    return ""


def _ReadWindows() -> list[App]:
    apps: list[App] = []
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
             "Get-StartApps | Select-Object Name,AppID | ConvertTo-Json -Compress"],
            capture_output=True, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        rows = json.loads(out.stdout.decode("utf-8", "replace") or "[]")
        for row in rows if isinstance(rows, list) else [rows]:
            name, appid = str(row.get("Name") or ""), str(row.get("AppID") or "")
            if not name or not appid or re.match(r"https?://", appid, re.I):
                continue                  # a web link pinned in the Start menu is not a program
            apps.append(App(name=name, launch=appid, kind="appid", ids=IdsOf(appid)))
    except Exception as exc:
        print(f"[InstalledApps] Start apps could not be read: {type(exc).__name__}: {exc}")
    # The desktops (the user's and everyone's): programs installed by hand often
    # have only a shortcut there.
    for csidl in (0x10, 0x19):            # DESKTOPDIRECTORY, COMMON_DESKTOPDIRECTORY
        folder = _WindowsFolder(csidl)
        for path in glob.glob(os.path.join(folder, "*.lnk")) if folder else []:
            name = os.path.splitext(os.path.basename(path))[0]
            apps.append(App(name=name, launch=path, kind="path", ids=IdsOf(name)))
    return apps


def _ReadMacos() -> list[App]:
    apps = []
    for folder in ("/Applications", "/System/Applications", "/System/Applications/Utilities",
                   os.path.expanduser("~/Applications")):
        for path in glob.glob(os.path.join(folder, "*.app")):
            name = os.path.splitext(os.path.basename(path))[0]
            apps.append(App(name=name, launch=path, kind="bundle", ids=IdsOf(name)))
    return apps


def _LinuxAppDirs() -> list[str]:
    home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    system = [d for d in (os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share").split(":") if d]
    extra = [os.path.join(home, "flatpak", "exports", "share"), "/var/lib/flatpak/exports/share",
             "/var/lib/snapd/desktop"]
    out = []
    for d in [home, *system, *extra]:
        folder = os.path.join(d, "applications")
        if folder not in out and os.path.isdir(folder):
            out.append(folder)
    return out


def DesktopEntry(path: str) -> dict:
    """The [Desktop Entry] keys of a .desktop file ({} when unreadable)."""
    out, names, section = {}, [], ""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if line.startswith("["):
                    section = line
                    continue
                if section != "[Desktop Entry]" or "=" not in line or line.startswith("#"):
                    continue
                key, value = (part.strip() for part in line.split("=", 1))
                if key == "Name" or key.startswith("Name["):
                    names.append(value)
                out.setdefault(key, value)
    except OSError:
        return {}
    out["_names"] = names
    return out


def _ReadLinux() -> list[App]:
    apps, seen = [], set()
    for folder in _LinuxAppDirs():
        for path in sorted(glob.glob(os.path.join(folder, "**", "*.desktop"), recursive=True)):
            desktop_id = os.path.relpath(path, folder)[:-len(".desktop")].replace(os.sep, "-")
            if desktop_id in seen:
                continue                      # an earlier folder's entry of this id wins
            seen.add(desktop_id)
            entry = DesktopEntry(path)
            hidden = any(entry.get(k, "").lower() == "true" for k in ("NoDisplay", "Hidden"))
            if hidden or entry.get("Type", "Application") != "Application" or not entry.get("_names"):
                continue
            ids = IdsOf(desktop_id)
            words = entry.get("Exec", "").split()
            if words and not (entry.get("X-Flatpak") or entry.get("X-SnapInstanceName")):
                ids += IdsOf(os.path.basename(words[0]))
            for name in dict.fromkeys(entry["_names"]):
                apps.append(App(name=name, launch=desktop_id, kind="desktop", ids=ids, path=path))
    return apps


_FIELD_CODES = re.compile(r"%[fFuUdDnNickvm]")


def ExecArgv(exec_line: str) -> list[str]:
    """A .desktop Exec line as a program and its arguments: field codes are for
    files and URLs, and none are passed; "%%" is "%"."""
    import shlex
    try:
        words = shlex.split(exec_line)
    except ValueError:
        return []
    out = []
    for w in words:
        w = _FIELD_CODES.sub("", w).replace("%%", "%")
        if w:
            out.append(w)
    return out


def _LaunchDesktop(app: App) -> bool:
    tries = []
    if app.path:
        tries.append(["gio", "launch", app.path])
    tries += [["gtk-launch", app.launch], ["gtk4-launch", app.launch]]
    if app.path:
        tries += [["kioclient", "exec", app.path], ["kioclient5", "exec", app.path]]
    for cmd in tries:
        if not shutil.which(cmd[0]):
            continue
        try:
            r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=15)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            return True
    entry = DesktopEntry(app.path) if app.path else {}
    if entry.get("Terminal", "").lower() == "true":
        return False
    argv = ExecArgv(entry.get("Exec", ""))
    if not argv or not shutil.which(argv[0]):
        return False
    subprocess.Popen(argv, cwd=entry.get("Path") or None, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def Catalog(refresh: bool = False) -> list[App]:
    """Every program this computer lists, cached. Empty when it cannot be read."""
    global _cache
    with _lock:
        stamp, apps = _cache
        if apps and not refresh and time.monotonic() - stamp < CACHE_S:
            return apps
        reader = Reader or {"Windows": _ReadWindows, "Darwin": _ReadMacos, "Linux": _ReadLinux}.get(_OS)
        try:
            apps = reader() if reader else []
        except Exception as exc:
            print(f"[InstalledApps] the list could not be read: {exc}")
            apps = []
        _cache = (time.monotonic(), apps)
        return apps


def Forget() -> None:
    """Drop the cached list (tests, and after an install)."""
    global _cache
    with _lock:
        _cache = (0.0, [])


# ── matching ─────────────────────────────────────────────────────────────────
def _Words(text: str) -> list[str]:
    return [w for w in (fold(p) for p in re.split(r"[\s._\-/\\]+", text or "")) if w]


def _Shared(a: str, b: str, both: bool = False, of_first: bool = False) -> float:
    """The longest run of letters two folded names share, as a share of the
    shorter one (`both`: of the longer one too); 0 when the run is too short to
    mean anything. `of_first`: the share of `a` alone - the name asked for must
    be mostly inside an identity part ("calculator" in "windowscalculator"),
    not the other way round ("photos" is most of nothing called "photoshop")."""
    if not a or not b:
        return 0.0
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    if m.size < MIN_SHARED:
        return 0.0
    if of_first:
        return m.size / len(a)
    return m.size / (max(len(a), len(b)) if both else min(len(a), len(b)))


def Score(query: str, app: App) -> int:
    """How surely `query` names `app`: 100 the same name, 90 the same identity,
    80 every word of one inside the other, 60-75 a long shared run of letters;
    0 not this program."""
    stem = re.sub(r"\.(exe|app|lnk|desktop)$", "", (query or "").strip(), flags=re.I)
    q, name = fold(stem), fold(app.name)
    if not q or not name:
        return 0
    if q == name:
        return 100
    if q in app.ids:
        return 90
    qw, nw = _Words(stem), _Words(app.name)
    if qw and nw and (set(nw) <= set(qw) or set(qw) <= set(nw)):
        return 80 - min(10, abs(len(qw) - len(nw)) * 3)
    best = max([_Shared(q, name, both=True)] + [_Shared(q, i, of_first=True) for i in app.ids])
    return int(60 + 15 * (best - SHARED_RATIO) / (1 - SHARED_RATIO)) if best >= SHARED_RATIO else 0


def _Parts(query: str) -> list[str]:
    """The query, and the parts of a "program - title" line copied whole."""
    parts = [p.strip() for p in re.split(r"\s[-–—|]\s", query or "") if p.strip()]
    return list(dict.fromkeys([(query or "").strip()] + parts))


def Best(query: str, apps: list[App]) -> Optional[App]:
    """The program in `apps` that `query` names, or None."""
    ranked = sorted(((Score(part, app), -len(app.name), app)
                     for part in _Parts(query) for app in apps),
                    key=lambda r: (r[0], r[1]), reverse=True)
    if ranked and ranked[0][0] >= GOOD_ENOUGH:
        return ranked[0][2]
    return None


def Find(query: str) -> Optional[App]:
    """The program `query` names, or None. Read again once on a miss: it may
    have been installed since the list was read."""
    for refresh in (False, True):
        apps = Catalog(refresh=refresh)
        if not apps:
            return None
        hit = Best(query, apps)
        if hit is not None:
            return hit
        if time.monotonic() - _cache[0] < 5:
            break                          # just read: reading again changes nothing
    return None


def Closest(query: str, n: int = 5) -> list[str]:
    """The names nearest to `query`, for telling a model what IS there."""
    apps = Catalog()
    q = fold(query)
    ranked = sorted(apps, key=lambda a: max([_Shared(q, fold(a.name))]
                                            + [_Shared(q, i) for i in a.ids]
                                            + [difflib.SequenceMatcher(None, q, fold(a.name)).ratio()]),
                    reverse=True)
    return list(dict.fromkeys(a.name for a in ranked))[:n]


def AskModel(prompt: str):
    """One small JSON question to Orion's own model; None when it cannot be
    asked. Tests replace this."""
    try:
        from Brain import Gemini
        return Gemini.AsJson(prompt, tier=Gemini.FAST, timeout_ms=15_000, default=None)
    except Exception as exc:
        print(f"[InstalledApps] the model could not be asked: {type(exc).__name__}")
        return None


def MeaningPrompt(query: str, names: list[str]) -> str:
    return ("A user asked to open a program on their computer. Which program on this "
            "computer's list do they mean? The name may be in any language, a "
            "translation, a nickname, an abbreviation or a description.\n\n"
            f"ASKED FOR: {query.strip()[:120]}\n\nINSTALLED PROGRAMS:\n" + "\n".join(names)
            + '\n\nReply with JSON only: {"name": "<exactly one name from the list>"} - '
              'or {"name": ""} when none of them is that program. Never a similar '
              'but different program.')


def FindByMeaning(query: str) -> Optional[App]:
    """The installed program a name MEANS when no spelling of it matches - a
    name said in another language than the system's ("Taschenrechner",
    "calculadora", "hesap makinesi" on an English Windows are Calculator), a
    nickname ("vs code"), a description ("the music app"). A small model reads
    the system's own list and picks one of ITS names; an answer that is not
    exactly on the list is not taken, so no program is invented. Asked only
    after a miss."""
    apps = Catalog()
    if not apps or not (query or "").strip():
        return None
    names = list(dict.fromkeys(a.name for a in apps))[:NAMES_SHOWN]
    answer = AskModel(MeaningPrompt(query, names))
    picked = str((answer or {}).get("name") or "").strip() if isinstance(answer, dict) else ""
    if not picked:
        return None
    return next((a for a in apps if a.name == picked), None)


def Launch(app: App) -> bool:
    """Start it the way the system starts it from its own menu. No shell."""
    try:
        if app.kind == "appid":
            subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app.launch}"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif app.kind == "path":
            os.startfile(app.launch)                  # noqa: S606 - a shortcut, no shell
        elif app.kind == "bundle":
            subprocess.Popen(["open", app.launch], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif app.kind == "desktop":
            if not _LaunchDesktop(app):
                print(f"[InstalledApps] {app.name!r}: nothing here could start {app.launch}.desktop")
                return False
        else:
            return False
        return True
    except Exception as exc:
        print(f"[InstalledApps] {app.name!r} could not be started: {exc}")
        return False
