#computer_settings.py
import json
import re
import shutil
import sys
import time
import subprocess
import platform
from pathlib import Path

from System.LazyImport import LazyModule, installed

# Imported on first USE, not at launch. This file has eighty-six `pyautogui.`
# call sites; not one of them changes — see core/lazyimport.py.
_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")


def ConfigurePyautogui(module) -> None:
    module.FAILSAFE = True
    module.PAUSE    = 0.05


pyautogui = LazyModule("pyautogui", ConfigurePyautogui)
pyperclip = LazyModule("pyperclip")

from Brain import Confirm, Outcome
from Brain.Undo import PushUndo

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"

if _OS == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}


def _GetBaseDir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent

def GetApiKey() -> str:
    path = _GetBaseDir() / "Config" / "ApiKeys.json"
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]

def GetMacosWifiInterface() -> str:
    try:
        result = subprocess.run(
            ["networksetup", "-listallhardwareports"],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5
        )
        lines = result.stdout.splitlines()
        for i, line in enumerate(lines):
            if "Wi-Fi" in line or "AirPort" in line:
                for j in range(i, min(i + 4, len(lines))):
                    if lines[j].startswith("Device:"):
                        return lines[j].split(":", 1)[1].strip()
    except Exception:
        pass
    return "en0" 

# ── Numbers the user said ────────────────────────────────────────────────────
# "Turn it up by 30", "brightness to 70", "scroll down 3", "zoom in three
# times": the number reaches the action (ported from Mark-LVIII). The volume
# keys used to be pressed five times whatever was asked — "volume up by 50"
# moved it by 10.
DEFAULT_STEP = 10            # volume / brightness up or down with no amount
DEFAULT_NOTCHES = 5          # scroll with no amount
MAX_NOTCHES = 60
MAX_TIMES = 20


def Number(value) -> int | None:
    """The whole number in a value: 40, 40.0, "40", "40%", "%40" -> 40.
    None when there is no number in it."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value))
    m = re.search(r"-?\d+(?:[.,]\d+)?", str(value))
    return int(round(float(m.group(0).replace(",", ".")))) if m else None


def StepOf(value) -> int:
    """How far an up/down moves: the amount said, else DEFAULT_STEP (1-100)."""
    n = Number(value)
    return DEFAULT_STEP if n is None else max(1, min(100, abs(n)))


def TimesOf(times, value=None) -> int:
    """How many times to repeat a key: `times`, else a number in `value`, else 1 (max 20)."""
    n = Number(times)
    if n is None:
        n = Number(value)
    return max(1, min(MAX_TIMES, n or 1))


def NotchesOf(value) -> int:
    """Wheel notches to scroll: the number said (default 5). A number above 60
    is an amount in pyautogui's Windows units (the old default was 500), so it
    is turned back into notches."""
    n = Number(value)
    n = DEFAULT_NOTCHES if n is None else abs(n)
    if n > MAX_NOTCHES:
        n = max(1, round(n / 120))
    return max(1, min(MAX_NOTCHES, n))


def WheelUnits(notches: int, os_name: str | None = None) -> int:
    """pyautogui.scroll's argument for `notches` wheel notches. On Windows its
    unit is 1/120 of a notch (WHEEL_DELTA), elsewhere a whole notch: the old
    scroll(500) moved about four notches on Windows and five hundred on Linux,
    and computer_control's "scroll 3" moved a Windows page by nothing."""
    return int(notches) * 120 if (os_name or _OS) == "Windows" else int(notches)


def VolumeStep(delta: int) -> None:
    """Move the volume by `delta` points: read the level and set it, so the
    change is the one asked for. The keys are only the fallback."""
    now = VolumeGet()
    if now is not None:
        VolumeSet(now + delta)
        return
    sign = "+" if delta > 0 else "-"
    if _OS == "Windows":
        key = "volumeup" if delta > 0 else "volumedown"
        for _ in range(max(1, round(abs(delta) / 2))):      # 2 points a press
            pyautogui.press(key)
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            f"set volume output volume (output volume of (get volume settings) {sign} {abs(delta)})"],
            capture_output=True)
    else:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{sign}{abs(delta)}%"],
            capture_output=True)


def VolumeUp(step: int = DEFAULT_STEP):
    VolumeStep(abs(int(step)))


def VolumeDown(step: int = DEFAULT_STEP):
    VolumeStep(-abs(int(step)))

def VolumeMute():
    """Toggle mute (toggle_mute)."""
    MuteSet(None)


def MuteGet() -> bool | None:
    """Is the output muted? None when this system will not say."""
    try:
        if _OS == "Windows":
            return bool(WinEndpointVolume().GetMute())
        if _OS == "Darwin":
            r = subprocess.run(["osascript", "-e", "output muted of (get volume settings)"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
            return r.stdout.strip().lower() == "true"
        r = subprocess.run(["pactl", "get-sink-mute", "@DEFAULT_SINK@"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        return "yes" in r.stdout.lower() if r.stdout.strip() else None
    except Exception:
        return None


def MuteSet(state: bool | None) -> None:
    """True mutes, False unmutes, None toggles. "unmute" used to toggle like
    "mute", so saying it on an unmuted PC muted it."""
    if _OS == "Windows":
        try:
            ep = WinEndpointVolume()
            ep.SetMute(int(not ep.GetMute()) if state is None else int(state), None)
            return
        except Exception as e:
            print(f"[Settings] pycaw mute failed, using the mute key: {e}")
            now = MuteGet()
            if state is None or now is None or now != state:
                pyautogui.press("volumemute")
    elif _OS == "Darwin":
        if state is None:
            state = not bool(MuteGet())
        subprocess.run(["osascript", "-e",
                        f"set volume {'with' if state else 'without'} output muted"],
            capture_output=True)
    else:
        arg = "toggle" if state is None else ("1" if state else "0")
        subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", arg],
            capture_output=True)


def WinEndpointVolume():
    """The Windows master-volume interface, across pycaw versions.

    TWO BUGS LIVED HERE, AND NEITHER ANNOUNCED ITSELF.

    1. `AudioUtilities.GetSpeakers()` used to return the raw COM device, and
       the code called `.Activate(...)` on it. Newer pycaw returns an
       `AudioDevice` WRAPPER instead, which has no `.Activate` — so every call
       raised AttributeError, was swallowed by the `except Exception: return
       None` around it, and `volume_get()` answered "this system does not
       report its volume" on a system that reports it fine. Undo for volume
       silently stopped registering, and so did every verification built on it.

    2. The percentage was computed as `10 ** (db / 20) * 100`, which converts
       decibels to an amplitude RATIO. That is not what the Windows slider
       shows: the slider is the scalar, and the two disagree by a lot —
       measured here, scalar 43% against a formula answering 0%.

    So: prefer the wrapper's own `EndpointVolume`, fall back to activating the
    inner device for older pycaw, and read the scalar rather than deriving a
    number from decibels.
    """
    from ctypes import cast, POINTER
    import comtypes
    from comtypes import CLSCTX_ALL
    from pycaw.pycaw import AudioUtilities, IAudioEndpointVolume

    # Tools run on worker threads, and COM must be started on each thread
    # that uses it. Without this every call from a tool failed with
    # "CoInitialize has not been called": volume_set fell back to pressing
    # mute twice (so the level never changed) and nothing could be read back.
    try:
        comtypes.CoInitialize()
    except OSError:
        pass                                    # already started on this thread

    speakers = AudioUtilities.GetSpeakers()
    endpoint = getattr(speakers, "EndpointVolume", None)
    if endpoint is not None:
        return endpoint
    dev = getattr(speakers, "_dev", speakers)
    return cast(dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None),
                POINTER(IAudioEndpointVolume))


def VolumeGet() -> int | None:
    """Current master volume 0-100, or None if this platform will not say.

    Undo needs a "before" value, and reading one is cheap on every OS we
    support. Where it is not readable the action simply is not registered as
    undoable — a wrong undo is worse than no undo."""
    try:
        if _OS == "Windows":
            return max(0, min(100, round(
                WinEndpointVolume().GetMasterVolumeLevelScalar() * 100)))
        if _OS == "Darwin":
            r = subprocess.run(["osascript", "-e", "output volume of (get volume settings)"],
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
            return max(0, min(100, int(r.stdout.strip())))
        r = subprocess.run(["pactl", "get-sink-volume", "@DEFAULT_SINK@"],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5)
        m = re.search(r"(\d+)%", r.stdout)
        return max(0, min(100, int(m.group(1)))) if m else None
    except Exception:
        return None


def BrightnessGet() -> int | None:
    """Current brightness 0-100, or None where it cannot be read."""
    try:
        if _OS == "Windows":
            r = subprocess.run(
                ["powershell", "-Command",
                 "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightness)"
                 ".CurrentBrightness"],
                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5, **_WIN_HIDE
            )
            return max(0, min(100, int(r.stdout.strip())))
        if _OS == "Linux" and subprocess.run(
                ["which", "brightnessctl"], capture_output=True).returncode == 0:
            cur = int(subprocess.run(["brightnessctl", "get"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout.strip())
            mx  = int(subprocess.run(["brightnessctl", "max"],
                                     capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=5).stdout.strip())
            return max(0, min(100, round(cur * 100 / mx))) if mx else None
    except Exception:
        pass
    return None


def BrightnessSet(value: int) -> None:
    """Set brightness to an absolute percentage — "brightness to 70" — and the
    way undo puts back a value captured before a change. Windows goes through
    WMI (the built-in display; an external monitor usually cannot be set from
    the computer, and then the read-back says so)."""
    value = max(0, min(100, int(value)))
    if _OS == "Windows":
        subprocess.run(
            ["powershell", "-Command",
             "(Get-WmiObject -Namespace root/wmi -Class WmiMonitorBrightnessMethods)"
             f".WmiSetBrightness(1, {value})"],
            capture_output=True, timeout=5, **_WIN_HIDE
        )
    elif _OS == "Darwin":
        # macOS has no command that takes a level, and its brightness keys move
        # it in sixteenths: to the bottom, then up to the level.
        ups = round(value / 6.25)
        subprocess.run(["osascript",
                        "-e", 'tell application "System Events"',
                        "-e", "repeat 16 times", "-e", "key code 145", "-e", "end repeat",
                        "-e", f"repeat {ups} times", "-e", "key code 144", "-e", "end repeat",
                        "-e", "end tell"], capture_output=True, timeout=20)
    elif _OS == "Linux":
        if shutil.which("brightnessctl"):
            subprocess.run(["brightnessctl", "set", f"{value}%"], capture_output=True)
        elif shutil.which("xrandr"):
            XrandrBrightness(target=value / 100)


def VolumeSet(value: int):
    value = max(0, min(100, int(value)))
    if _OS == "Windows":
        try:
            # Scalar, not decibels: this is the number the Windows slider shows,
            # so "set the volume to 40" lands where the user expects rather than
            # wherever a dB conversion happens to put it.
            endpoint = WinEndpointVolume()
            endpoint.SetMasterVolumeLevelScalar(value / 100.0, None)
            # A level asked for is a level to be heard — the volume keys unmute
            # too. Setting 60 on a muted machine used to leave it silent.
            if value > 0 and endpoint.GetMute():
                endpoint.SetMute(0, None)
            return
        except Exception as e:
            # The old fallback pressed mute twice, which changes nothing. Each
            # volume key moves the slider two points: to the bottom, then up.
            print(f"[Settings] pycaw failed, using the volume keys: {e}")
            for _ in range(50):
                pyautogui.press("volumedown")
            for _ in range(round(value / 2)):
                pyautogui.press("volumeup")
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e", f"set volume output volume {value}"],
            capture_output=True)
        if value > 0:
            subprocess.run(["osascript", "-e", "set volume output muted false"],
                capture_output=True)
        return
    else:
        subprocess.run(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{value}%"],
            capture_output=True)
        if value > 0:
            subprocess.run(["pactl", "set-sink-mute", "@DEFAULT_SINK@", "0"],
                capture_output=True)
        return


def XrandrBrightness(target: float | None = None, delta: float = 0.0) -> None:
    """Linux without brightnessctl: xrandr's brightness on the first connected
    output, 0.1-1.0. Done in Python rather than the shell one-liner it
    replaces, whose inner quotes the shell stripped (it could never run)."""
    out = subprocess.run(["xrandr", "--verbose"], capture_output=True, text=True,
                         encoding="utf-8", errors="replace", timeout=5).stdout
    name = next((line.split()[0] for line in out.splitlines() if " connected" in line), None)
    if not name:
        return
    m = re.search(r"Brightness:\s*([\d.]+)", out)
    current = float(m.group(1)) if m else 1.0
    new = target if target is not None else current + delta
    subprocess.run(["xrandr", "--output", name, "--brightness", f"{max(0.1, min(1.0, new)):.2f}"],
                   capture_output=True, timeout=5)


def BrightnessStep(delta: int) -> None:
    if _OS == "Darwin":
        code = 144 if delta > 0 else 145
        presses = max(1, round(abs(delta) / 6.25))        # a key press is a sixteenth
        subprocess.run(["osascript", "-e", 'tell application "System Events"',
                        "-e", f"repeat {presses} times", "-e", f"key code {code}",
                        "-e", "end repeat", "-e", "end tell"], capture_output=True, timeout=15)
        return
    now = BrightnessGet()
    if now is not None:
        BrightnessSet(now + delta)
        return
    if _OS == "Linux" and shutil.which("xrandr"):
        XrandrBrightness(delta=delta / 100)
    # Windows with no readable brightness is an external monitor, which WMI
    # cannot drive; the caller reports that it could not be read back.


def BrightnessUp(step: int = DEFAULT_STEP):
    BrightnessStep(abs(int(step)))


def BrightnessDown(step: int = DEFAULT_STEP):
    BrightnessStep(-abs(int(step)))

def close_app():
    """Removed. Closing an application now lives in computer_control.

    WHAT THIS USED TO BE, AND WHY IT HAD TO GO

        if _OS == "Darwin": pyautogui.hotkey("command", "q")
        else:               pyautogui.hotkey("alt", "f4")

    Two lines with no target. It sent the quit chord to WHATEVER WINDOW HAD
    FOCUS — and while somebody is talking to the assistant, the window with
    focus is very often the assistant. That is the whole of the bug people
    reported as "I asked it to close an app and it closed itself".

    It could not be fixed by aiming better. "The focused window" is the wrong
    idea: the user names an application, so the application is what has to be
    found. `computer_control` action='close_app' does that — matched against
    what is actually running, never the assistant's own process tree, asked
    politely so unsaved work survives, and checked afterwards.

    The function stays as a named refusal rather than disappearing, because a
    model that learnt the old name from an older prompt will still reach for
    it, and a KeyError here would surface as "computer_settings failed" with
    nothing to act on.
    """
    return Outcome.failed(
        "close_app",
        "this action needs to know WHICH application to close - use the "
        "computer_control tool with action='close_app' and the application's "
        "name in 'app_name'",
    )

def CloseWindow():
    if _OS == "Darwin": pyautogui.hotkey("command", "w")
    else:               pyautogui.hotkey("ctrl", "w")

def _FullScreen():
    if _OS == "Darwin": pyautogui.hotkey("ctrl", "command", "f")
    else:               pyautogui.press("f11")

def MinimizeWindow():
    if _OS == "Darwin": pyautogui.hotkey("command", "m")
    else:               pyautogui.hotkey("win", "down")

def MaximizeWindow():
    if _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell application "System Events" to keystroke "f" '
            'using {control down, command down}'],
            capture_output=True)
    elif _OS == "Windows":
        pyautogui.hotkey("win", "up")
    else:
        try:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-b", "add,maximized_vert,maximized_horz"],
                capture_output=True)
        except Exception:
            pyautogui.hotkey("super", "up")

def SnapLeft():
    if _OS == "Windows":
        pyautogui.hotkey("win", "left")
    elif _OS == "Darwin":
        # macOS has no built-in snap; try Rectangle app shortcut if installed
        try:
            subprocess.run(["open", "-a", "Rectangle"], capture_output=True, timeout=1)
        except Exception:
            pass
        pyautogui.hotkey("ctrl", "option", "left")
    else:  # Linux
        try:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-e", "0,0,0,960,1080"],
                capture_output=True)
        except Exception:
            pass

def SnapRight():
    if _OS == "Windows":
        pyautogui.hotkey("win", "right")
    elif _OS == "Darwin":
        try:
            subprocess.run(["open", "-a", "Rectangle"], capture_output=True, timeout=1)
        except Exception:
            pass
        pyautogui.hotkey("ctrl", "option", "right")
    else:  # Linux
        try:
            subprocess.run(["wmctrl", "-r", ":ACTIVE:", "-e", "0,960,0,960,1080"],
                capture_output=True)
        except Exception:
            pass

def SwitchWindow():
    if _OS == "Darwin": pyautogui.hotkey("command", "tab")
    else:               pyautogui.hotkey("alt", "tab")

def ShowDesktop():
    if _OS == "Darwin":   pyautogui.hotkey("fn", "f11")
    elif _OS == "Windows": pyautogui.hotkey("win", "d")
    else:                  pyautogui.hotkey("super", "d")

def OpenTaskManager():
    if _OS == "Windows":
        pyautogui.hotkey("ctrl", "shift", "esc")
    elif _OS == "Darwin":
        subprocess.Popen(["open", "-a", "Activity Monitor"])
    else:
        for cmd in [["gnome-system-monitor"], ["xfce4-taskmanager"], ["htop"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                break


def FocusSearch():
    if _OS == "Darwin": pyautogui.hotkey("command", "l")
    else:               pyautogui.hotkey("ctrl", "l")

def PauseVideo():      pyautogui.press("space")


# ── Media keys ───────────────────────────────────────────────────────────────
# The system media keys reach whatever is playing — music, a browser tab, a
# video app — without its window having focus (pause_video's space bar goes to
# whatever is in front, which is often Orion). On Linux, playerctl talks to the
# players directly (MPRIS), where an X key name may not exist.
def Media(key: str, playerctl_cmd: str) -> None:
    if _OS == "Linux" and shutil.which("playerctl"):
        subprocess.run(["playerctl", playerctl_cmd], capture_output=True, timeout=5)
        return
    pyautogui.press(key)


def MediaPlayPause(): Media("playpause", "play-pause")
def MediaNext():      Media("nexttrack", "next")
def MediaPrevious():  Media("prevtrack", "previous")
def MediaStop():      Media("stop", "stop")

def RefreshPage():
    if _OS == "Darwin": pyautogui.hotkey("command", "r")
    else:               pyautogui.press("f5")

def CloseTab():
    if _OS == "Darwin": pyautogui.hotkey("command", "w")
    else:               pyautogui.hotkey("ctrl", "w")

def NewTab():
    if _OS == "Darwin": pyautogui.hotkey("command", "t")
    else:               pyautogui.hotkey("ctrl", "t")

def NextTab():
    if _OS == "Darwin": pyautogui.hotkey("command", "shift", "bracketright")
    else:               pyautogui.hotkey("ctrl", "tab")

def PrevTab():
    if _OS == "Darwin": pyautogui.hotkey("command", "shift", "bracketleft")
    else:               pyautogui.hotkey("ctrl", "shift", "tab")

def go_back():
    if _OS == "Darwin": pyautogui.hotkey("command", "left")
    else:               pyautogui.hotkey("alt", "left")

def go_forward():
    if _OS == "Darwin": pyautogui.hotkey("command", "right")
    else:               pyautogui.hotkey("alt", "right")

def _ZoomIn():
    if _OS == "Darwin": pyautogui.hotkey("command", "equal")
    else:               pyautogui.hotkey("ctrl", "equal")

def _ZoomOut():
    if _OS == "Darwin": pyautogui.hotkey("command", "minus")
    else:               pyautogui.hotkey("ctrl", "minus")

def ZoomReset():
    if _OS == "Darwin": pyautogui.hotkey("command", "0")
    else:               pyautogui.hotkey("ctrl", "0")

def FindOnPage():
    if _OS == "Darwin": pyautogui.hotkey("command", "f")
    else:               pyautogui.hotkey("ctrl", "f")

def ReloadPageN(n: int):
    for _ in range(max(1, n)):
        RefreshPage()
        time.sleep(0.8)


def ScrollUp(notches: int = DEFAULT_NOTCHES):    pyautogui.scroll(WheelUnits(abs(int(notches))))
def ScrollDown(notches: int = DEFAULT_NOTCHES):  pyautogui.scroll(-WheelUnits(abs(int(notches))))

def ScrollTop():
    if _OS == "Darwin": pyautogui.hotkey("command", "up")
    else:               pyautogui.hotkey("ctrl", "home")

def ScrollBottom():
    if _OS == "Darwin": pyautogui.hotkey("command", "down")
    else:               pyautogui.hotkey("ctrl", "end")

def PageUp():   pyautogui.press("pageup")
def PageDown(): pyautogui.press("pagedown")


def copy():
    if _OS == "Darwin": pyautogui.hotkey("command", "c")
    else:               pyautogui.hotkey("ctrl", "c")

def paste():
    if _OS == "Darwin": pyautogui.hotkey("command", "v")
    else:               pyautogui.hotkey("ctrl", "v")

def cut():
    if _OS == "Darwin": pyautogui.hotkey("command", "x")
    else:               pyautogui.hotkey("ctrl", "x")

def undo():
    if _OS == "Darwin": pyautogui.hotkey("command", "z")
    else:               pyautogui.hotkey("ctrl", "z")

def redo():
    if _OS == "Darwin": pyautogui.hotkey("command", "shift", "z")
    else:               pyautogui.hotkey("ctrl", "y")

def _SelectAll():
    if _OS == "Darwin": pyautogui.hotkey("command", "a")
    else:               pyautogui.hotkey("ctrl", "a")

def SaveFile():
    if _OS == "Darwin": pyautogui.hotkey("command", "s")
    else:               pyautogui.hotkey("ctrl", "s")

def PressEnter():   pyautogui.press("enter")
def PressEscape():  pyautogui.press("escape")
def PressKey(key: str): pyautogui.press(key)

def TypeText(text: str, press_enter_after: bool = False):
    if not text:
        return
    if _PYPERCLIP:
        try:
            saved = pyperclip.paste()
        except Exception:
            saved = None
        pyperclip.copy(str(text))
        time.sleep(0.15)
        paste()
        if saved is not None:        # give the user's clipboard back
            time.sleep(0.3)
            try:
                pyperclip.copy(saved)
            except Exception:
                pass
    else:
        pyautogui.write(str(text), interval=0.03)
    if press_enter_after:
        time.sleep(0.1)
        pyautogui.press("enter")

def TakeScreenshot():
    if _OS == "Windows":
        pyautogui.hotkey("win", "shift", "s")
    elif _OS == "Darwin":
        pyautogui.hotkey("command", "shift", "3")
    else:
        for cmd in [["scrot"], ["gnome-screenshot"], ["import", "-window", "root", "screenshot.png"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                return
        pyautogui.hotkey("ctrl", "print_screen")

def LockScreen():
    if _OS == "Windows":
        pyautogui.hotkey("win", "l")
    elif _OS == "Darwin":
        subprocess.run(["pmset", "displaysleepnow"], capture_output=True)
    else:
        for cmd in [
            ["gnome-screensaver-command", "-l"],
            ["xdg-screensaver", "lock"],
            ["loginctl", "lock-session"],
        ]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.run(cmd, capture_output=True)
                return

def OpenSystemSettings():
    if _OS == "Windows":
        pyautogui.hotkey("win", "i")
    elif _OS == "Darwin":
        subprocess.Popen(["open", "-a", "System Preferences"])
    else:
        for cmd in [["gnome-control-center"], ["xfce4-settings-manager"], ["kcmshell5"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                return

def OpenFileExplorer():
    if _OS == "Windows":
        pyautogui.hotkey("win", "e")
    elif _OS == "Darwin":
        subprocess.Popen(["open", str(Path.home())])
    else:
        for cmd in [["nautilus"], ["thunar"], ["dolphin"], ["nemo"]]:
            if subprocess.run(["which", cmd[0]], capture_output=True).returncode == 0:
                subprocess.Popen(cmd)
                return
        subprocess.Popen(["xdg-open", str(Path.home())])

def SleepDisplay():
    if _OS == "Windows":
        try:
            import ctypes
            ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        except Exception as e:
            print(f"[Settings] sleep_display failed: {e}")
    elif _OS == "Darwin":
        subprocess.run(["pmset", "displaysleepnow"], capture_output=True)
    else:
        subprocess.run(["xset", "dpms", "force", "off"], capture_output=True)

def OpenRun():
    if _OS == "Windows":
        pyautogui.hotkey("win", "r")

def DarkMode():
    if _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell app "System Events" to tell appearance preferences '
            'to set dark mode to not dark mode'],
            capture_output=True)
    elif _OS == "Windows":
        try:
            import winreg
            key_path = r"SOFTWARE\Microsoft\Windows\CurrentVersion\Themes\Personalize"
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_ALL_ACCESS)
            current, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
            winreg.SetValueEx(key, "AppsUseLightTheme", 0, winreg.REG_DWORD, 1 - current)
            winreg.SetValueEx(key, "SystemUsesLightTheme", 0, winreg.REG_DWORD, 1 - current)
            winreg.CloseKey(key)
        except Exception as e:
            print(f"[Settings] dark_mode registry failed: {e}")
    else:
        try:
            result = subprocess.run(
                ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
                capture_output=True, text=True, encoding="utf-8", errors="replace"
            )
            current = result.stdout.strip()
            new_scheme = "'default'" if "dark" in current else "'prefer-dark'"
            subprocess.run(
                ["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", new_scheme],
                capture_output=True
            )
        except Exception as e:
            print(f"[Settings] dark_mode Linux failed: {e}")

def ToggleWifi():
    if _OS == "Darwin":
        iface = GetMacosWifiInterface()
        result = subprocess.run(
            ["networksetup", "-getairportpower", iface],
            capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
        state = "off" if "On" in result.stdout else "on"
        subprocess.run(["networksetup", "-setairportpower", iface, state],
            capture_output=True)
    elif _OS == "Windows":
        # Raise on failure so the confirm worker reports it instead of "done".
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "$ErrorActionPreference = 'Stop';"
             "$adapter = Get-NetAdapter | Where-Object {$_.PhysicalMediaType -eq 'Native 802.11'} | Select-Object -First 1;"
             "if (-not $adapter) { throw 'no WiFi adapter found' };"
             "if ($adapter.Status -eq 'Up') { Disable-NetAdapter -Name $adapter.Name -Confirm:$false }"
             "else { Enable-NetAdapter -Name $adapter.Name -Confirm:$false }"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=20, **_WIN_HIDE
        )
        if result.returncode != 0:
            err = (result.stderr or "").strip()
            low = err.lower()
            if "access" in low or "administrator" in low or "permission" in low:
                raise RuntimeError("switching WiFi needs Orion to run as administrator")
            if "no wifi adapter" in low:
                raise RuntimeError("no WiFi adapter was found")
            raise RuntimeError(err.splitlines()[0][:200] if err else "the WiFi switch failed")
    else:
        try:
            result = subprocess.run(["nmcli", "radio", "wifi"], capture_output=True, text=True, encoding="utf-8", errors="replace")
            state  = "off" if "enabled" in result.stdout else "on"
            subprocess.run(["nmcli", "radio", "wifi", state], capture_output=True)
        except Exception as e:
            print(f"[Settings] toggle_wifi Linux failed: {e}")

def RestartComputer():
    if _OS == "Windows":
        subprocess.run(["shutdown", "/r", "/t", "10"], capture_output=True, **_WIN_HIDE)
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell application "System Events" to restart'],
            capture_output=True)
    else:
        subprocess.run(["systemctl", "reboot"], capture_output=True)

def ShutdownComputer():
    if _OS == "Windows":
        subprocess.run(["shutdown", "/s", "/t", "10"], capture_output=True)
    elif _OS == "Darwin":
        subprocess.run(["osascript", "-e",
            'tell application "System Events" to shut down'],
            capture_output=True)
    else:
        subprocess.run(["systemctl", "poweroff"], capture_output=True)

ACTION_MAP: dict[str, callable] = {
    "volume_up":           VolumeUp,
    "volume_down":         VolumeDown,
    "mute":                lambda: MuteSet(True),
    "unmute":              lambda: MuteSet(False),
    "toggle_mute":         VolumeMute,
    "brightness_up":       BrightnessUp,
    "brightness_down":     BrightnessDown,
    "sleep_display":       SleepDisplay,
    "screen_off":          SleepDisplay,
    "pause_video":         PauseVideo,
    "play_pause":          PauseVideo,
    "media_play_pause":    MediaPlayPause,
    "media_next":          MediaNext,
    "next_track":          MediaNext,
    "media_previous":      MediaPrevious,
    "previous_track":      MediaPrevious,
    "media_stop":          MediaStop,
    "close_app":           close_app,
    "close_window":        CloseWindow,
    "full_screen":         _FullScreen,
    "fullscreen":          _FullScreen,
    "minimize":            MinimizeWindow,
    "maximize":            MaximizeWindow,
    "snap_left":           SnapLeft,
    "snap_right":          SnapRight,
    "switch_window":       SwitchWindow,
    "show_desktop":        ShowDesktop,
    "task_manager":        OpenTaskManager,
    "focus_search":        FocusSearch,
    "refresh_page":        RefreshPage,
    "reload":              RefreshPage,
    "close_tab":           CloseTab,
    "new_tab":             NewTab,
    "next_tab":            NextTab,
    "prev_tab":            PrevTab,
    "go_back":             go_back,
    "go_forward":          go_forward,
    "zoom_in":             _ZoomIn,
    "zoom_out":            _ZoomOut,
    "zoom_reset":          ZoomReset,
    "find_on_page":        FindOnPage,
    "scroll_up":           ScrollUp,
    "scroll_down":         ScrollDown,
    "scroll_top":          ScrollTop,
    "scroll_bottom":       ScrollBottom,
    "page_up":             PageUp,
    "page_down":           PageDown,
    "copy":                copy,
    "paste":               paste,
    "cut":                 cut,
    "undo":                undo,
    "redo":                redo,
    "select_all":          _SelectAll,
    "save":                SaveFile,
    "enter":               PressEnter,
    "escape":              PressEscape,
    "screenshot":          TakeScreenshot,
    "lock_screen":         LockScreen,
    "open_settings":       OpenSystemSettings,
    "file_explorer":       OpenFileExplorer,
    "open_run":            OpenRun,
    "dark_mode":           DarkMode,
    "toggle_wifi":         ToggleWifi,
    "restart":             RestartComputer,
    "shutdown":            ShutdownComputer,
}

# ── What needs a human, and what just needs an undo ──────────────────────────
#
# The old gate was `_DANGEROUS_ACTIONS = {"restart", "shutdown"}` checked against
# a `confirmed` parameter the MODEL filled in — so the model confirmed its own
# shutdowns, and everything else (switching off the WiFi this assistant is
# talking over) had no gate at all.
#
# Two lists now, and the split is about reversibility, not about how alarming
# the word sounds:
#
#   _IRREVERSIBLE — a human presses a button on the HUD. Nothing else.
#   everything else — done immediately, with an undo pushed if it can be undone.
#
# Asking before every action is what makes an assistant unusable, and every
# question costs a round trip. Undo is both faster and safer than a prompt.
_IRREVERSIBLE = {
    "restart":     ("Restart this computer",
                    "Anything unsaved will be lost. The computer restarts in 10 seconds."),
    "shutdown":    ("Shut this computer down",
                    "Anything unsaved will be lost. The computer powers off in 10 seconds."),
    # Not obviously destructive, and that is exactly why it was missed: turning
    # the WiFi off cuts the assistant's own connection to the Live API, so it
    # cannot be asked to turn it back on.
    "toggle_wifi": ("Switch WiFi off or on",
                    "If this switches WiFi off, ORION loses its connection and "
                    "cannot switch it back on by voice."),
    # The Run box runs whatever is typed into it next ("shutdown /s"), which
    # walked straight around the two confirmations above.
    "open_run":    ("Open the Run box",
                    "Whatever is typed into it next runs as a command."),
}

# Kept so anything still importing the old name keeps working.
_DANGEROUS_ACTIONS = set(_IRREVERSIBLE)


# ── Local intent resolution ──────────────────────────────────────────────────
#
# This used to be an entire extra Gemini call, made INSIDE the tool: the Live
# model called computer_settings, and computer_settings then asked a second
# model which action was meant. Every "turn the volume down" paid for two round
# trips — and when that second call failed, the fallback was
# `description.lower().replace(" ", "_")`, which turns the Turkish for "turn it
# down" into `sesi_kis`, i.e. straight to "Unknown action".
#
# Nothing here needs a language model. The Live model already understands the
# sentence; it only needed the vocabulary, which the tool declaration now spells
# out in full. What is left is spelling tolerance, and difflib does that in
# microseconds instead of ~600 ms and a quota unit.
_ALIASES = {
    "volume_up":       ("louder", "raise volume", "turn it up", "increase volume"),
    "volume_down":     ("quieter", "lower volume", "turn it down", "decrease volume"),
    "mute":            ("silence", "sound off", "no sound"),
    "brightness_up":   ("brighter", "raise brightness", "increase brightness"),
    "brightness_down": ("dimmer", "dim", "lower brightness", "decrease brightness"),
    "close_window":    ("close this", "close it"),
    "full_screen":     ("fullscreen", "maximise screen"),
    "show_desktop":    ("minimise everything", "go to desktop"),
    "lock_screen":     ("lock", "lock the pc", "lock computer"),
    "sleep_display":   ("screen off", "turn off the screen", "display off"),
    "dark_mode":       ("night mode", "light mode", "toggle theme"),
    "toggle_wifi":     ("wifi", "wi-fi", "internet off", "internet on"),
    "task_manager":    ("processes", "task list"),
    "screenshot":      ("capture screen", "take a screenshot", "snip"),
    "refresh_page":    ("refresh", "reload page"),
    "new_tab":         ("open a tab", "open new tab"),
    "shutdown":        ("power off", "turn off the computer", "switch off the pc"),
    "restart":         ("reboot", "restart the pc"),
    "unmute":          ("sound on",),
    "media_next":      ("next song", "next track", "skip song", "skip track"),
    "media_previous":  ("previous song", "previous track", "last song"),
    "media_play_pause": ("play music", "pause music", "resume music", "play pause"),
}

_VALUE_ACTIONS = {"volume_set", "type_text", "press_key", "reload_n",
                  "scroll_up", "scroll_down", "brightness_set"}

# `value` is how far these move, not how many times to call them.
_STEP_ACTIONS = {"volume_up", "volume_down", "brightness_up", "brightness_down"}

# A key press worth repeating: "zoom in three times", "back two pages".
_REPEATABLE = {"zoom_in", "zoom_out", "next_tab", "prev_tab", "go_back", "go_forward",
               "page_up", "page_down", "undo", "redo", "enter", "escape", "close_tab",
               "new_tab", "media_next", "media_previous", "next_track", "previous_track"}

# Window actions belong to window_control: by the app's name, never Orion's own
# window, read back from the system. Here they are only redirected there.
_WINDOW = {"minimize": "minimize", "maximize": "maximize", "snap_left": "snap_left",
           "snap_right": "snap_right", "restore_window": "restore"}


def Normalise(text: str) -> str:
    return (text or "").strip().lower().replace("-", "_").replace(" ", "_")


def DetectAction(description: str) -> dict:
    """Resolve a free-text description to an action name, locally.

    Returns {"action": name, "value": ...}; `action` is "" when nothing matched,
    which the caller turns into a message naming real candidates — one round
    trip, and only in the case that used to cost one anyway."""
    raw  = (description or "").strip()
    norm = Normalise(raw)
    if not norm:
        return {"action": "", "value": None}

    known = set(ACTION_MAP) | _VALUE_ACTIONS

    # 1. Already an action name.
    if norm in known:
        return {"action": norm, "value": None}

    low = raw.lower()

    # Whole words only: "processes" holds "ses", "clock" holds "lock".
    def HasWord(phrase: str) -> bool:
        return re.search(rf"(?<!\w){re.escape(phrase)}(?!\w)", low) is not None

    # 2. "set volume to 30", "sesi 30 yap" — a number next to a volume word.
    num = re.search(r"(\d{1,3})\s*%?", low)
    # Volume words must start a word (Turkish "sesi", "sesini" still match).
    if num and any(re.search(rf"(?<!\w){w}", low)
                   for w in ("volume", "ses", "sound", "lautstärke", "lautstark", "громкост")):
        return {"action": "volume_set", "value": max(0, min(100, int(num.group(1))))}
    # "brightness 70", "set the brightness to 40%".
    if num and re.search(r"(?<!\w)(brightness|parlaklık|parlaklik|helligkeit|brillo)", low):
        return {"action": "brightness_set", "value": max(0, min(100, int(num.group(1))))}

    # 3. Alias phrases.
    for action, phrases in _ALIASES.items():
        if any(Normalise(p) == norm or HasWord(p) for p in phrases):
            return {"action": action, "value": None}

    # 4. Fuzzy match on the action names — catches "fullscren", "volumeup".
    import difflib
    close = difflib.get_close_matches(norm, sorted(known), n=1, cutoff=0.72)
    if close:
        return {"action": close[0], "value": None}

    # 5. Substring: "increase_the_brightness" contains "brightness".
    for action in sorted(known, key=len, reverse=True):
        if len(action) > 4 and (action in norm or norm in action):
            return {"action": action, "value": None}

    return {"action": "", "value": None}


def Suggest(description: str) -> str:
    """What to tell the model when nothing matched. Names real actions so its
    retry lands, instead of the old 'Unknown action' dead end."""
    import difflib
    near = difflib.get_close_matches(Normalise(description),
                                     sorted(ACTION_MAP), n=5, cutoff=0.3)
    hint = ", ".join(near) if near else ", ".join(sorted(ACTION_MAP)[:12])
    return Outcome.ask(
        "computer_settings",
        f"'{description}' does not match any computer action - the closest "
        f"are: {hint}. Which was meant?",
        said=description)

def computer_settings(
    parameters: dict = None,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    if not _PYAUTOGUI:
        return Outcome.failed(
            "computer_settings",
            "pyautogui is not installed, so the keyboard cannot be driven - "
            "run: pip install pyautogui")

    params      = parameters or {}
    raw_action  = params.get("action", "").strip()
    description = params.get("description", "").strip()
    value       = params.get("value", None)

    if not raw_action and description:
        detected   = DetectAction(description)
        raw_action = detected.get("action", "")
        if value is None:
            value = detected.get("value")

    action = raw_action.lower().strip().replace(" ", "_").replace("-", "_")

    if not action:
        return Suggest(description or raw_action)

    print(f"[Settings] Action: {action}  Value: {value}  OS: {_OS}")
    if player:
        print(f"[Settings] {action}")            # terminal, not the HUD

    # ── The gate ─────────────────────────────────────────────────────────────
    # A human presses a button, or this does not happen. The model can no longer
    # write its own permission slip, and the action itself is handed to the UI
    # rather than performed here — so returning early is not "declining", it is
    # "parked until someone says yes".
    if action in _IRREVERSIBLE:
        title, detail = _IRREVERSIBLE[action]
        func = ACTION_MAP.get(action)
        if func is None:
            return Outcome.failed("computer_settings",
                                  "that is not an action this tool has",
                                  wanted=raw_action)
        if Confirm.PendingTitle():
            return Outcome.ask(
                "computer_settings",
                "there is already a confirmation waiting on screen - the user "
                "has to answer that one first",
                wanted=action)
        return Confirm.request(
            key=action, title=title, detail=detail,
            run=lambda f=func, a=action: (f(), f"{a} done.")[1],
        )

    if action in _WINDOW and _OS == "Windows":
        from Actions.WindowControl import window_control
        return window_control({"action": _WINDOW[action], "app": params.get("app") or ""})

    if action in ("volume_set", "set_volume"):
        action = "volume_set"
        try:
            target = Number(value)
            if target is None:
                # "Set the volume" with the number lost on the way used to
                # become 50. A level nobody said is a question.
                return Outcome.ask("computer_settings", "what volume, from 0 to 100?",
                                   wanted="volume_set")
            target = max(0, min(100, target))
            before = VolumeGet()
            VolumeSet(target)
            if before is not None:
                PushUndo(f"volume {before}% → {target}%",
                          lambda b=before: (VolumeSet(b), f"Back to {b}%.")[1])
            now = VolumeGet()
            if now is None:
                return Outcome.unverified(
                    "computer_settings",
                    "this system does not report its volume, so the new "
                    "level could not be read back", wanted=action, asked=target)
            return Outcome.done("computer_settings", wanted=action,
                                volume=now, verified=True)
        except Exception as e:
            return Outcome.failed("computer_settings",
                                  f"the volume could not be set: {e}", wanted=action)

    if action in ("type_text", "write_on_screen", "type", "write"):
        text = str(value or params.get("text", "")).strip()
        if not text:
            return Outcome.failed("computer_settings",
                                  "no text was given to type", wanted=action)
        enter_after = str(params.get("press_enter", "false")).lower() in ("true", "1", "yes")
        TypeText(text, press_enter_after=enter_after)
        return Outcome.done("computer_settings", wanted=action,
                            typed=text[:60])

    if action == "press_key":
        key = str(value or params.get("key", "")).strip()
        if not key:
            return Outcome.failed("computer_settings",
                                  "no key was given to press", wanted=action)
        times = TimesOf(params.get("times"))
        for i in range(times):
            PressKey(key)
            if i + 1 < times:
                time.sleep(0.08)
        return Outcome.done("computer_settings", wanted=action, key=key,
                            times=times if times > 1 else None)

    if action in ("reload_n", "refresh_n", "reload_page_n"):
        try:
            ReloadPageN(int(value or 1))
            return Outcome.done("computer_settings", wanted=action,
                                times=value or 1)
        except Exception as e:
            return Outcome.failed("computer_settings",
                                  f"the reload failed: {e}", wanted=action)

    if action in ("scroll_up", "scroll_down"):
        notches = NotchesOf(value)
        (ScrollUp if action == "scroll_up" else ScrollDown)(notches)
        return Outcome.done("computer_settings", wanted=action, notches=notches)

    if action in ("brightness_set", "set_brightness"):
        action = "brightness_set"
        target = Number(value)
        if target is None:
            return Outcome.ask("computer_settings", "what brightness, from 0 to 100?",
                               wanted="brightness_set")
        target = max(0, min(100, target))
        before = BrightnessGet()
        try:
            BrightnessSet(target)
        except Exception as e:
            return Outcome.failed("computer_settings",
                                  f"the brightness could not be set: {e}", wanted=action)
        if before is not None:
            PushUndo(f"brightness {before}% → {target}%",
                      lambda b=before: (BrightnessSet(b), f"Brightness back to {b}%.")[1])
        now = BrightnessGet()
        if now is None:
            return Outcome.unverified(
                "computer_settings",
                "this display does not report its brightness, so the new level could "
                "not be read back - an external monitor usually cannot be set from the "
                "computer at all", wanted=action, asked=target)
        if abs(now - target) > 2:
            return Outcome.unverified("computer_settings",
                                      f"the brightness reads {now}% after asking for {target}%",
                                      wanted=action, brightness=now)
        return Outcome.done("computer_settings", wanted=action, brightness=now, verified=True)

    func = ACTION_MAP.get(action)
    if not func:
        return Suggest(raw_action or description)

    # ── Capture "before" so the change can be taken back ─────────────────────
    # Read-then-write is the whole mechanism for settings: there is no clever
    # inverse to compute, just a value to remember. Where the platform will not
    # tell us the current value, nothing is registered — an undo that restores
    # a guess is worse than no undo at all.
    _before = None
    if action in ("mute", "unmute", "toggle_mute"):
        _before = ("mute", MuteGet())
    elif action in ("volume_up", "volume_down"):
        _before = ("volume", VolumeGet())
    elif action in ("brightness_up", "brightness_down"):
        _before = ("brightness", BrightnessGet())

    # How far, and how many times. "Louder by 30" is a step of 30; "zoom in
    # three times" is three presses. Neither number used to reach the action.
    step = StepOf(value)
    times = TimesOf(params.get("times"), value) if action in _REPEATABLE else 1

    try:
        if action in _STEP_ACTIONS:
            func(step)
        else:
            for i in range(times):
                func()
                if i + 1 < times:
                    time.sleep(0.08)
    except Exception as e:
        print(f"[Settings] Action failed ({action}): {e}")
        return Outcome.failed("computer_settings", f"it failed: {e}",
                              wanted=action)

    if _before:
        kind, old = _before
        if old is not None:
            if kind == "mute":
                PushUndo(f"sound ({action})",
                          lambda b=old: (MuteSet(b), "Sound muted again." if b else "Sound back on.")[1])
            elif kind == "volume":
                PushUndo(f"volume ({action})",
                          lambda b=old: (VolumeSet(b), f"Volume back to {b}%.")[1])
            elif kind == "brightness":
                PushUndo(f"brightness ({action})",
                          lambda b=old: (BrightnessSet(b), f"Brightness back to {b}%.")[1])
    elif action == "dark_mode":
        # A pure toggle: calling it again is the undo.
        PushUndo("dark mode toggled",
                  lambda: (DarkMode(), "Theme switched back.")[1])

    # ── Say what is known, and only that ─────────────────────────────────────
    #
    # This used to be `return f"Done: {action}."`, sent whether or not anything
    # had changed, because `func()` returns nothing and nobody looked.
    #
    # WHERE THE LINE IS, AND WHY IT IS NOT "VERIFY EVERYTHING"
    #     Volume and brightness are a state the machine will read back, and the
    #     "before" value has ALREADY been read two blocks above for undo — so
    #     checking costs one more call and turns a claim into a fact.
    #
    #     Most of the other fifty-odd actions are a keystroke sent to whatever
    #     has focus, and there is nothing to read. But they are also things the
    #     user is looking straight at: scrolling, switching tabs, snapping a
    #     window. Hedging on those would have the assistant say "I sent a scroll
    #     and cannot confirm it" about something the person just watched happen,
    #     which is noise dressed as honesty.
    #
    #     So the rule is not "verify everything", it is: claim an OUTCOME only
    #     where the outcome was observed, and otherwise claim only what was
    #     actually done. `open_app` lied because it reported an application
    #     opening from a shell starting — two different events. Reporting a
    #     keystroke as a keystroke is not that.
    if _before and _before[0] == "mute":
        now = MuteGet()
        want = {"mute": True, "unmute": False}.get(action, None if _before[1] is None else not _before[1])
        if now is None or want is None:
            return Outcome.unverified("computer_settings",
                                      "this system does not report whether it is muted",
                                      wanted=action)
        if now != want:
            return Outcome.unverified("computer_settings",
                                      f"the sound still reads {'muted' if now else 'on'}",
                                      wanted=action)
        return Outcome.done("computer_settings", wanted=action, muted=now, verified=True)

    if _before:
        kind, old_value = _before
        now = VolumeGet() if kind == "volume" else BrightnessGet()
        if old_value is None or now is None:
            return Outcome.unverified(
                "computer_settings",
                f"this system does not report its {kind}, so the change could "
                f"not be read back",
                wanted=action)
        if now == old_value:
            return Outcome.unverified(
                "computer_settings",
                f"the {kind} still reads {now}% - it may already have been at "
                f"the limit, or this system may not have accepted the change",
                wanted=action, value=now)
        return Outcome.done("computer_settings", wanted=action,
                            **{kind: now}, changed_by=step, verified=True)

    return Outcome.done("computer_settings", wanted=action,
                        times=times if times > 1 else None)


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "computer_settings",
    "description": "Controls the computer: volume, mute, brightness, media playback (play/pause, next, previous, stop), keyboard shortcuts, typing text on screen, fullscreen, dark mode, WiFi, restart, shutdown, scrolling, tab management, zoom, screenshots, lock screen, refresh/reload page. Use for ANY single computer control command. NUMBERS MATTER: a level the user names is volume_set / brightness_set with value = that level ('volume to 100', 'max' = 100, 'half' = 50); an amount to change by is volume_up / volume_down / brightness_up / brightness_down with value = the amount ('30 louder' = 30; no amount = 10). Never approximate a level with repeated up/down calls. scroll_up / scroll_down: value = wheel notches (default 5). For a key worth repeating (zoom_in, next_tab, go_back, page_down, undo, press_key...) pass `times`. Media keys reach music and video apps without focusing them. WINDOWS of an app (minimize, maximize, snap left/right, bring to front, move to another monitor) and ONE app's own volume are the window_control tool, not this one. restart, shutdown and toggle_wifi put a confirmation on the user's screen and do NOT happen until they press it — never claim they are done. Volume, mute, brightness and dark mode can be reversed with the `undo` tool.",
    # Used in place of `description` only when a small model is on a tool
    # budget - Gemini still gets the full text. See providers/schema.py.
    "brief": (
        "Changes a computer setting: volume, brightness, media keys, WiFi, power. Name the action in 'action'. Windows of an app are window_control."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            # The exact vocabulary, spelled out.
            #
            # This used to say only "The action to perform", so the model
            # usually filled `description` instead — and computer_settings then
            # made a SECOND Gemini call, inside the tool, purely to translate
            # that sentence into one of these names. Every "turn the volume
            # down" cost two model round trips.
            #
            # Naming the actions here costs ~600 characters once per session and
            # removes a whole round trip from every computer command.
            "action": {
                "type": "STRING",
                "description": (
                    "The exact action. Prefer this over `description` — pick one of: "
                    "volume_up | volume_down | volume_set | mute | unmute | toggle_mute | "
                    "brightness_up | brightness_down | brightness_set | sleep_display | "
                    "media_play_pause | media_next | media_previous | media_stop | "
                    "pause_video | close_window | full_screen | "
                    "switch_window | show_desktop | task_manager | focus_search | "
                    "refresh_page | close_tab | new_tab | next_tab | prev_tab | "
                    "go_back | go_forward | zoom_in | zoom_out | zoom_reset | "
                    "find_on_page | scroll_up | scroll_down | scroll_top | "
                    "scroll_bottom | page_up | page_down | copy | paste | cut | "
                    "undo | redo | select_all | save | enter | escape | press_key | "
                    "type_text | screenshot | lock_screen | open_settings | "
                    "file_explorer | open_run | dark_mode | toggle_wifi | "
                    "restart | shutdown"
                )
            },
            "description": {
                "type": "STRING",
                "description": (
                    "Fallback only, when no action name above fits. "
                    "Resolved locally — no extra model call."
                )
            },
            "value": {
                "type": "STRING",
                "description": ("volume_set / brightness_set: the level, 0-100. volume_up/down, "
                                "brightness_up/down: the amount to change by (default 10). "
                                "scroll_up/down: wheel notches. Also text to type, key name, etc.")
            },
            "times": {
                "type": "STRING",
                "description": "How many times to repeat a key action (zoom_in, next_tab, go_back, press_key...). Default 1."
            }
        },
        "required": []
    },
    "handler": computer_settings,
}
