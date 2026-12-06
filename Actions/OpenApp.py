"""
ORION action — open an application, and know whether it actually opened.

WHAT WAS WRONG WITH THIS FILE
    It answered "Opened Spotify." whenever its launcher returned True, and on
    Windows the launcher returned True immediately after

        subprocess.Popen(app_name, shell=True)

    which succeeds because a SHELL started — not because an application did. A
    misspelling, an app that was never installed, an installer that moved:
    every one of them produced "Opened Spotify.", said out loud, while nothing
    appeared on screen.

    The same line was also a command injection. `shutil.which(name.split(".")[0])`
    passed "notepad.exe & whoami" because `which("notepad")` succeeds, and the
    whole string then went to a shell unquoted. Verified before it was changed.

WHAT IT DOES NOW
    * No shell, anywhere. Executables are resolved to a path and started as an
      argument vector; URI schemes go through the OS handler.
    * It watches the process table for a NEW process answering to the name, and
      only says `done` when one appears. When none does, it says `unverified`
      and the assistant tells the user it could not confirm — which is true,
      and is something they can act on.
    * It answers in milliseconds and verifies behind that, so asking to open
      something no longer costs the conversation one to four seconds.

WHY IT IS NOT A LIST OF APPLICATIONS
    Nothing here knows in advance what exists. Verification asks the running
    machine what appeared; matching compares against whatever is running. The
    alias map in core/appidentity.py covers the handful of names that differ
    BETWEEN OPERATING SYSTEMS and restricts nothing — every other name falls
    through untouched, which is what makes software nobody here has heard of
    work exactly as well as the software we have.
"""
import os
import platform
import shutil
import subprocess
import threading
import time
from typing import Optional

from Interface import AppIdentity
from Brain import Outcome
from System import InstalledApps
from System.LazyImport import LazyModule, installed

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_SYSTEM = platform.system()          # "Windows" | "Darwin" | "Linux"

# How long to keep watching for the application to appear. Chosen from the two
# ends of the range rather than the middle: a text editor is up in a fraction
# of a second, a game launcher can take ten, and a limit that suits the first
# reports the second as broken.
_LAUNCH_TIMEOUT = 12.0

# Nothing here is a keyword list. The Start-Menu / Spotlight fallback types the
# name and presses Enter, which is what a person does, and works in every
# language the desktop is running in.
_SEARCH_SETTLE = 0.8


# ─────────────────────────────────────────────────────────────────────────────
#  Per-OS launching — no shell on any path
# ─────────────────────────────────────────────────────────────────────────────
def FromCatalog(app_name: str) -> Optional[bool]:
    """Start the program the system's own list of installed programs (Start
    Menu + Store apps; System/InstalledApps.py) has under this name: True
    started, False listed but would not start, None not in the list (or no list
    could be read)."""
    app = InstalledApps.Find(app_name)
    if app is None:
        return None
    print(f"[open_app] {app_name!r} is {app.name!r} in the system's list")
    return InstalledApps.Launch(app)


def LastResort(app_name: str) -> bool:
    """The desktop's search box - ONLY when the system's list of programs could
    not be read at all. With a list, a name it does not have is not a program
    here, and the search box would turn it into a WEB search (Enter opened the
    browser on "calculatorapp.exe" in Mark-LVIII's beta)."""
    if InstalledApps.Catalog():
        return False
    return DesktopSearch(app_name)


def DesktopSearch(app_name: str) -> bool:
    """Type the name into the desktop's own search and press Enter.

    Used only when the system's list of installed programs cannot be read (see
    LastResort). It cannot be verified from its own return value — which is
    fine, because nothing here is trusted on its own; the process table decides.
    """
    if not _PYAUTOGUI:
        return False
    try:
        if _SYSTEM == "Darwin":
            pyautogui.hotkey("command", "space")
        else:
            pyautogui.press("win")
        time.sleep(_SEARCH_SETTLE)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(_SEARCH_SETTLE)
        pyautogui.press("enter")
        return True
    except Exception as exc:
        print(f"[open_app] desktop search failed: {exc}")
        return False


def LaunchWindows(app_name: str) -> bool:
    """-> was a launch REQUESTED successfully. Never 'did it open'.

    Three routes, none of them a shell:

      1. an executable on PATH, started as a one-element argument vector. The
         old code passed the raw string with shell=True, which is what let
         "notepad.exe & whoami" run two things.
      2. a URI scheme such as `ms-settings:` — handed to the OS handler with
         os.startfile, which is what the shell would have called anyway,
         without a command line for anything to be appended to.
      3. the system's own list of installed programs (Start Menu and Store
         apps), started the way the Start Menu starts them.
      4. only when that list cannot be read: the Start Menu, typed.
    """
    # A scheme, not a path: "ms-settings:", "spotify:", "steam://run/...".
    # Known app schemes only: file:, search-ms:, ms-msdt: and friends open
    # files or run tools, and an app NAME never needs them.
    scheme, _, rest = app_name.partition(":")
    if scheme and len(scheme) > 1 and ":" in app_name:
        if scheme.lower() not in _APP_SCHEMES:
            print(f"[open_app] refused scheme {scheme!r}")
            return False
        try:
            os.startfile(app_name)               # noqa: S606 — no shell involved
            return True
        except Exception as exc:
            print(f"[open_app] startfile failed for {app_name!r}: {exc}")
        return LastResort(app_name)

    # An app name, never a path: which() returns any absolute .exe it is
    # given, and the Start Menu runs a typed path too.
    if _LooksLikePath(app_name):
        print(f"[open_app] refused a path: {app_name!r}")
        return False

    resolved = shutil.which(app_name)
    if resolved:
        try:
            subprocess.Popen(
                [resolved],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        except Exception as exc:
            print(f"[open_app] Popen failed for {resolved!r}: {exc}")

    listed = FromCatalog(app_name)
    if listed is not None:
        return listed
    return LastResort(app_name)


# URI schemes that start an application and nothing else.
_APP_SCHEMES = {
    "ms-settings", "ms-windows-store", "ms-photos", "ms-clock", "ms-calculator",
    "calculator", "ms-paint", "ms-screenclip", "ms-teams", "msteams", "xbox",
    "spotify", "steam", "discord", "whatsapp", "tg", "slack", "zoommtg",
    "com.epicgames.launcher", "outlookmail", "mailto", "skype", "notion",
    "obsidian", "vscode", "figma",
}


def _LooksLikePath(name: str) -> bool:
    return ("/" in name or "\\" in name or name.startswith(".")
            or (len(name) > 1 and name[1] == ":"))


def LaunchMacos(app_name: str) -> bool:
    if _LooksLikePath(app_name):
        return False
    for candidate in (app_name, f"{app_name}.app"):
        try:
            result = subprocess.run(
                ["open", "-a", candidate], capture_output=True, timeout=8
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen(
                [binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception:
            pass

    listed = FromCatalog(app_name)
    return listed if listed is not None else LastResort(app_name)


_LINUX_TERMINALS = [
    "x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
    "xterm", "lxterminal", "mate-terminal", "tilix", "alacritty", "kitty",
]


def LaunchLinux(app_name: str) -> bool:
    if _LooksLikePath(app_name):
        return False
    # "terminal" means whichever one this distribution actually ships.
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINALS:
            path = shutil.which(term)
            if not path:
                continue
            try:
                subprocess.Popen(
                    [path], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                )
                return True
            except Exception:
                continue

    binary = (
        shutil.which(app_name)
        or shutil.which(app_name.lower())
        or shutil.which(app_name.lower().replace(" ", "-"))
        or shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen(
                [binary], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
            )
            return True
        except Exception:
            pass

    for name in (
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ):
        try:
            result = subprocess.run(
                ["gtk-launch", name], capture_output=True, timeout=5
            )
            if result.returncode == 0:
                return True
        except FileNotFoundError:
            break
        except Exception:
            pass

    try:
        result = subprocess.run(
            ["xdg-open", app_name], capture_output=True, timeout=5
        )
        if result.returncode == 0:
            return True
    except Exception:
        pass

    listed = FromCatalog(app_name)
    return listed if listed is not None else LastResort(app_name)


_LAUNCHERS = {
    "Windows": LaunchWindows,
    "Darwin": LaunchMacos,
    "Linux": LaunchLinux,
}


# ─────────────────────────────────────────────────────────────────────────────
#  HUD helpers — no-ops without a player, exactly as the whatsapp plugins do
# ─────────────────────────────────────────────────────────────────────────────
def _log(player, message: str) -> None:
    if player:
        try:
            player.WriteLog(message)
        except Exception:
            pass


def Say(player, instruction: str) -> None:
    if player and hasattr(player, "request_say"):
        try:
            player.request_say(instruction)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  Launch + verify, off the conversation's thread
# ─────────────────────────────────────────────────────────────────────────────
def LaunchAndVerify(player, spoken: str, launcher_name: str,
                       before: set[int]) -> None:
    """The part that takes seconds. Speaks ONLY when something needs saying.

    Silence means it worked: the window is on the user's screen and a second
    announcement over the top of it is noise — the same reasoning
    whatsapp_call.py applies to a phone that is already ringing.
    """
    try:
        launcher = _LAUNCHERS[_SYSTEM]
        requested = launcher(launcher_name)
        if not requested and launcher_name.lower() != spoken.lower():
            requested = launcher(spoken)

        appeared = AppIdentity.WaitForLaunch(
            spoken, before, timeout=_LAUNCH_TIMEOUT
        )
        if appeared is not None:
            _log(player, f"ORION: {appeared.label} is open.")
            return

        if not requested:
            trouble = (f"{spoken} could not be started - nothing on this system "
                       f"answers to that name, so it may not be installed")
        else:
            trouble = (f"{spoken} was asked to start but no new application "
                       f"appeared within {int(_LAUNCH_TIMEOUT)} seconds, so it "
                       f"is NOT confirmed open - it may be slow to load, or not "
                       f"installed under that name")

        _log(player, f"ORION: {trouble}")
        Say(player, "Tell the user, in one short sentence in their own "
                     f"language: {trouble}")
    except Exception as exc:
        print(f"[open_app] {type(exc).__name__}: {exc}")
        Say(player, "Tell the user, in one short sentence in their own "
                     f"language: opening {spoken} failed - {exc}")


# ─────────────────────────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────────────────────────
def open_app(parameters=None, response=None, player=None,
             session_memory=None) -> str:
    spoken = ((parameters or {}).get("app_name") or "").strip()
    if not spoken:
        return Outcome.failed("open_app", "no application name was given")

    if _SYSTEM not in _LAUNCHERS:
        return Outcome.failed(
            "open_app", f"this operating system ({_SYSTEM}) is not supported",
            app=spoken,
        )

    # Already open? Then there is nothing to launch and nothing to wait for,
    # and saying so is more useful than a second copy. This is also the one
    # branch that can answer `done` immediately, because the evidence is
    # already in hand rather than somewhere in the next ten seconds.
    #
    # include_self, unlike the close path, and for the opposite reason. There
    # the assistant's own processes must never be a TARGET; here the question
    # is only "is this already running", and it is already running whether the
    # process belongs to us or not. Without this, asking to open the very
    # application the assistant lives inside reports `started` and goes off to
    # launch a second copy of it — seen exactly that way, against a packaged
    # build whose siblings the close guard had just learnt to protect.
    if not Startable(AppIdentity.LauncherName(spoken)) and not Startable(spoken):
        # No spelling of it is installed: the name may be in another language
        # than the system's ("Taschenrechner", "calculadora", "hesap makinesi"),
        # a nickname or a description. The system's own list decides, before
        # anything is looked for or started under the wrong name.
        meant = InstalledApps.FindByMeaning(spoken)
        if meant is not None:
            print(f"[open_app] {spoken!r} means {meant.name!r} on this system")
            spoken = meant.name
    listed = InstalledApps.Find(spoken)
    if listed is not None and _SYSTEM == "Windows":
        # Its window on the taskbar, minimised or behind others, by the name the
        # system shows for it: a Store app's window belongs to the frame host,
        # not to its own process, so raising the process misses it. Checked:
        # done only when it is really in front.
        raised = RaiseListed(listed.name)
        if raised:
            _log(player, f"ORION: {listed.name} brought to the front.")
            return Outcome.done("open_app", app=spoken, matched=listed.name,
                                already_running=True, focused=True, verified=True)
    existing = AppIdentity.running(spoken, include_self=True)
    if existing and listed is not None:
        # The system lists a program by this name, so "already running" means
        # THAT program's process - not any window whose title has the words in
        # it ("system settings" must not raise a browser tab titled so).
        variants = AppIdentity.SpellingVariants(spoken)
        existing = [m for m in existing
                    if any(AppIdentity.Score(q, m.name, []) > 0 for q in variants)]
    if existing:
        best = existing[0]
        # ALREADY RUNNING IS NOT ALREADY DONE.
        #
        # This branch used to report "it was already open" and stop. That is
        # true and useless: an application running behind three other windows
        # is not on the user's screen, nothing changed when they asked, and
        # from where they are sitting the assistant did not open anything.
        # Reported as a bug in exactly those words — "it does not even open
        # applications" — with WhatsApp and Edge both running in the tray.
        #
        # Clicking a taskbar icon for a running app raises its window. So does
        # this. When there is no window to raise — a background service, or an
        # app that has gone to the tray — focus() says so and the launcher runs
        # below, which is what brings a tray app back.
        # Try every candidate, not just the best-scoring one.
        #
        # A modern application is many processes and only one of them owns the
        # window. Ranking puts the exact name match first, and on Windows that
        # is routinely a background service: measured here, `WhatsApp` and
        # `msedge` both scored 100 on processes with no window at all, so
        # focusing "the best match" focused nothing and the branch gave up.
        #
        # Store apps are the harder half of the same thing — their window
        # belongs to ApplicationFrameHost, not to the app's own process — which
        # is why failing all of these falls through to the launcher rather than
        # reporting failure. Typing the name into the Start Menu raises a
        # running Store app, and that is the path that ends up serving them.
        for candidate in existing[:8]:
            if AppIdentity.focus(candidate):
                _log(player, f"ORION: {candidate.label} brought to the front.")
                return Outcome.done(
                    "open_app", app=spoken, matched=candidate.label,
                    already_running=True, focused=True, verified=True,
                )
        print(f"[open_app] {best.label} is running but no window could be "
              f"raised — launching it instead, which is what brings back an "
              f"app that is only in the tray.")

    launcher_name = AppIdentity.LauncherName(spoken)
    if not Startable(launcher_name) and not Startable(spoken):
        # Said now, not twelve seconds later, so the model can pick a listed
        # program or ask - never open a different program in its place.
        near = InstalledApps.Closest(spoken)
        return Outcome.failed(
            "open_app", f"no program called {spoken!r} is installed here"
            + (f"; the closest names the system lists: {', '.join(near)}" if near else "")
            + ". Never open a different program instead. If the user named it in "
              "their own language, try once more with the name the program has "
              "on this system (usually its English name); otherwise tell the user",
            app=spoken)
    before = AppIdentity.Snapshot()
    _log(player, f"ORION: Opening {spoken}…")

    threading.Thread(
        target=LaunchAndVerify,
        args=(player, spoken, launcher_name, before),
        daemon=True, name=f"open-app-{spoken[:20]}",
    ).start()

    # Facts, not a sentence. Handing the model a finished English sentence is
    # an invitation to repeat it verbatim — whatsapp_call.py has the receipt:
    # a request made in Turkish came back in English, padded with an offer
    # nobody had made. The model writes the sentence, in the user's language.
    return Outcome.started("open_app", app=spoken)


def Startable(name: str) -> bool:
    """Can this name be started at all: on the PATH, an app URI scheme, in the
    system's list of programs - or no list could be read (then the desktop's
    search is still tried, as before)."""
    if not name or _LooksLikePath(name):
        return False
    if shutil.which(name):
        return True
    scheme, _, _rest = name.partition(":")
    if ":" in name and scheme.lower() in _APP_SCHEMES:
        return True
    if _SYSTEM == "Linux" and name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        return True
    if _SYSTEM == "Darwin":
        return True                    # `open -a` knows names the folders do not show
    return not InstalledApps.Catalog() or InstalledApps.Find(name) is not None


def RaiseListed(name: str) -> bool:
    """Bring forward a taskbar window of the program the system lists as
    `name` (never Orion's own). -> it is in front now, read back."""
    try:
        from Actions import WindowControl
        own_pids, own_hwnds = WindowControl.OwnWindows()
        want = AppIdentity.fold(name)
        for row in WindowControl.NotOurs(WindowControl.TaskbarWindows(), own_pids, own_hwnds):
            if want not in (AppIdentity.fold(WindowControl.Label(row)),
                            AppIdentity.fold(str(row.get("product") or ""))):
                continue
            ok, _said = WindowControl._WinDo("focus", row["hwnd"])
            if ok:
                return True
    except Exception as exc:
        print(f"[open_app] the taskbar window could not be raised: {exc}")
    return False


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "open_app",
    "description": (
        "Opens an application on this computer. Use whenever the user asks to "
        "open, launch or start any app or program. Put the application's name "
        "in 'app_name' exactly as the user said it. "
        "This tool answers immediately and confirms the launch in the "
        "background: on status=started say only that it is opening, never that "
        "it is open. If it does not appear, you will be told separately - "
        "relay that plainly rather than claiming success. Never say you opened "
        "something without calling this tool. "
        "To CLOSE an application use computer_control with action='close_app', "
        "not this tool. "
        "DO NOT use this tool to reach a WEB PAGE. 'open Chrome and go to "
        "YouTube', 'open YouTube', 'search the web' are all browser_control "
        "alone - it opens the browser itself. Calling open_app for the browser "
        "first and browser_control after it launches the browser TWICE, the "
        "second copy on a different profile, which is what puts a 'Who's using "
        "Chrome?' picker on the screen. Use this tool only when the user wants "
        "the application and nothing in it."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app_name": {
                "type": "STRING",
                "description": (
                    "The application's REAL name, not the user's shorthand. "
                    "Expand abbreviations and nicknames before passing them: "
                    "'wp' or 'whats' is 'WhatsApp', 'ig' is 'Instagram', 'vs "
                    "code' is 'Visual Studio Code'. A two-letter fragment "
                    "matches the wrong program - 'wp' finds WPS Office. Any "
                    "application on the machine works (Start Menu and Store "
                    "apps included); a name in another language is matched to "
                    "the installed list by meaning. If the tool says it is not "
                    "installed, never open a different program instead."
                ),
            }
        },
        "required": ["app_name"],
    },
    "handler": open_app,
}
