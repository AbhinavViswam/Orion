"""window_control, opening apps from the installed-programs list, and the
controls that take the number you said (ported from Mark-LVIII).

Only the pure parts and the decisions are tested here: nothing in this file
minimises, moves or closes a real window, launches a program, or changes the
volume or brightness - every call that would is replaced first."""
import unittest
from unittest import mock

import Tests.Helpers  # noqa: F401  (paths)
from Actions import ComputerSettings as CS
from Actions import OpenApp
from Actions import WindowControl as WC
from System import InstalledApps as IA
from System.FastCommands import Find


def _Row(hwnd, pid, process, title="", product="", minimized=False):
    return {"hwnd": hwnd, "pid": pid, "process": process, "title": title, "product": product,
            "minimized": minimized}


class TestMonitorArithmetic(unittest.TestCase):
    def TestPickMonitor(self):
        self.assertEqual(WC.PickMonitor(0, 2, "next"), (1, ""))
        self.assertEqual(WC.PickMonitor(1, 2, "next"), (0, ""))             # wraps round
        self.assertEqual(WC.PickMonitor(0, 3, "previous"), (2, ""))
        self.assertEqual(WC.PickMonitor(0, 3, "2"), (1, ""))
        self.assertEqual(WC.PickMonitor(0, 3, "monitor 3"), (2, ""))
        self.assertEqual(WC.PickMonitor(2, 3, "first"), (0, ""))
        self.assertEqual(WC.PickMonitor(0, 2, "other"), (1, ""))
        self.assertEqual(WC.PickMonitor(0, 2, None), (1, ""))

    def TestAMonitorThatDoesNotExistIsRefused(self):
        target, why = WC.PickMonitor(0, 2, "3")
        self.assertIsNone(target)
        self.assertIn("has 2", why)
        self.assertIsNone(WC.PickMonitor(0, 2, "0")[0])
        self.assertIsNone(WC.PickMonitor(0, 2, "banana")[0])
        self.assertEqual(WC.PickMonitor(0, 1, "next"), (None, "there is only one monitor"))

    def TestMonitorIndexAndMove(self):
        mons = [(0, 0, 1920, 1040), (1920, 0, 4480, 1400)]
        self.assertEqual(WC.MonitorIndex((100, 100, 900, 700), mons), 0)
        self.assertEqual(WC.MonitorIndex((2000, 100, 2600, 700), mons), 1)
        self.assertEqual(WC.MonitorIndex((-5000, 0, -4000, 10), mons), 0)
        # A window a quarter of the way across monitor 1 lands a quarter across monitor 2.
        x, y, w, h = WC.MovedRect((480, 260, 1280, 860), mons[0], mons[1])
        self.assertEqual((x, w, h), (1920 + 640, 800, 600))
        self.assertTrue(0 <= y <= 1400 - 600)
        # Bigger than the target monitor: shrunk to it and kept on it.
        x, y, w, h = WC.MovedRect((2000, 0, 4400, 1400), mons[1], mons[0])
        self.assertEqual((w, h), (1920, 1040))
        self.assertEqual((x, y), (0, 0))

    def TestSnapHalves(self):
        self.assertEqual(WC.SnapArea((0, 0, 1920, 1040), "snap_left"), (0, 0, 960, 1040))
        self.assertEqual(WC.SnapArea((1920, 0, 4480, 1400), "snap_right"), (3200, 0, 4480, 1400))
        self.assertTrue(WC.SameArea((0, 0, 962, 1038), (0, 0, 960, 1040)))
        self.assertFalse(WC.SameArea((0, 0, 1920, 1040), (0, 0, 960, 1040)))


class TestNeverOrionsOwn(unittest.TestCase):
    ROWS = [_Row(1, 100, "python.exe", "ORION"), _Row(2, 200, "conhost.exe", "cmd"),
            _Row(3, 300, "Spotify.exe", "Song", "Spotify"), _Row(4, 400, "chrome.exe", "Mail", "Google Chrome"),
            _Row(5, 500, "ApplicationFrameHost.exe", "Calculator", "Application Frame Host")]

    def TestOwnProcessesAndConsoleAreLeftOut(self):
        left = WC.NotOurs(self.ROWS, {100}, {2})
        self.assertEqual([r["hwnd"] for r in left], [3, 4, 5])

    def TestCloseOthersKeepsWhatWasNamedAndNeverOrion(self):
        groups = WC.ToClose(self.ROWS, ["spotify"], {100, 200})
        self.assertEqual(sorted(groups), ["Calculator", "Google Chrome"])
        self.assertEqual(sorted(WC.ToClose(self.ROWS, ["Chrome", "calculator"], {100, 200})), ["Spotify"])

    def TestLabels(self):
        self.assertEqual(WC.Label(_Row(1, 1, "WINWORD.EXE", "Doc1", "Microsoft Word")), "Microsoft Word")
        self.assertEqual(WC.Label(_Row(1, 1, "notepad.exe", "x", "Microsoft Windows Operating System")), "notepad")
        self.assertEqual(WC.Label(self.ROWS[4]), "Calculator")              # a Store app: its window's title

    def TestParseKeep(self):
        self.assertEqual(WC.ParseKeep("Spotify and Chrome"), ["Spotify", "Chrome"])
        self.assertEqual(WC.ParseKeep(["Spotify", " "]), ["Spotify"])
        self.assertEqual(WC.ParseKeep(None), [])

    def TestTheFrontmostWindowThatIsNotOrions(self):
        with mock.patch.object(WC, "TaskbarWindows", lambda: list(self.ROWS)), \
                mock.patch.object(WC, "OwnWindows", lambda: ({100}, {2})):
            self.assertEqual(WC.WindowsOf("")[0]["hwnd"], 3)

    def TestANamedStoreAppIsFoundByItsWindowTitle(self):
        with mock.patch.object(WC, "TaskbarWindows", lambda: list(self.ROWS)), \
                mock.patch.object(WC, "OwnWindows", lambda: ({100}, {2})), \
                mock.patch.object(WC.AppIdentity, "running", lambda *a, **k: []):
            self.assertEqual([r["hwnd"] for r in WC.WindowsOf("calculator")], [5])


class TestWindowControlTool(unittest.TestCase):
    def Run(self, params, did=(True, "minimized"), rows=None):
        rows = rows if rows is not None else [_Row(3, 300, "Spotify.exe", "Song", "Spotify")]
        calls = []

        def FakeDo(action, hwnd, monitor=""):
            calls.append((action, hwnd, monitor))
            return did
        with mock.patch.object(WC, "_OS", "Windows"), \
                mock.patch.object(WC, "WindowsOf", lambda app: rows), \
                mock.patch.object(WC, "_WinDo", FakeDo):
            return WC.window_control(params), calls

    def TestDoneOnlyWhenReadBack(self):
        out, calls = self.Run({"action": "minimise", "app": "spotify"})
        self.assertTrue(out.startswith("status=done"), out)
        self.assertEqual(calls, [("minimize", 3, "")])

    def TestAWindowThatDidNotMoveIsNotReportedAsMoved(self):
        out, _ = self.Run({"action": "snap_left"}, did=(False, "on the left half"))
        self.assertTrue(out.startswith("status=failed"), out)
        self.assertIn("did not change", out)

    def TestMonitorIsPassedOn(self):
        _, calls = self.Run({"action": "move_to_monitor", "monitor": "2"}, did=(True, "on monitor 2"))
        self.assertEqual(calls, [("move_to_monitor", 3, "2")])

    def TestNoWindow(self):
        out, _ = self.Run({"action": "maximize", "app": "spotify"}, rows=[])
        self.assertTrue(out.startswith("status=failed"))

    def TestUnknownAction(self):
        self.assertTrue(WC.window_control({"action": "explode"}).startswith("status=failed"))

    def TestCloseOthersAsksOnScreenFirst(self):
        rows = [_Row(1, 100, "python.exe", "ORION"), _Row(3, 300, "Spotify.exe", "S", "Spotify"),
                _Row(4, 400, "chrome.exe", "Mail", "Google Chrome")]
        from Brain import Confirm
        asked = {}

        def Request(key, title, detail, run):
            asked.update(key=key, title=title, detail=detail)
            return "[CONFIRMATION_PENDING] ..."
        closed = []
        with mock.patch.object(WC, "_OS", "Windows"), \
                mock.patch.object(WC, "TaskbarWindows", lambda: rows), \
                mock.patch.object(WC, "OwnWindows", lambda: ({100}, set())), \
                mock.patch.object(WC, "_CloseRows", lambda g: closed.append(g)), \
                mock.patch.object(Confirm, "PendingTitle", lambda: ""), \
                mock.patch.object(Confirm, "request", Request):
            out = WC.window_control({"action": "close_others", "keep": ["spotify"]})
        self.assertIn("CONFIRMATION_PENDING", out)
        self.assertEqual(asked["title"], "Close 1 apps")
        self.assertIn("Google Chrome", asked["detail"])
        self.assertNotIn("python", asked["detail"])
        self.assertEqual(closed, [])                                          # nothing before the press

    def TestAppVolumeTarget(self):
        self.assertEqual(WC.AppVolumeTarget("mute", 50), (True, None, ""))
        self.assertEqual(WC.AppVolumeTarget("unmute", 50), (False, None, ""))
        self.assertEqual(WC.AppVolumeTarget("40%", 50), (False, 40, ""))
        self.assertEqual(WC.AppVolumeTarget("0", 50), (None, 0, ""))
        self.assertEqual(WC.AppVolumeTarget("down", 50), (False, 40, ""))
        self.assertEqual(WC.AppVolumeTarget("down 20", 50), (False, 30, ""))
        self.assertEqual(WC.AppVolumeTarget("up by 80", 50), (False, 100, ""))
        self.assertEqual(WC.AppVolumeTarget("down", 5), (None, 0, ""))
        self.assertTrue(WC.AppVolumeTarget("loud-ish", 50)[2])


class TestInstalledApps(unittest.TestCase):
    APPS = [IA.App("Calculator", "Microsoft.WindowsCalculator_8wekyb3d8bbwe!App", "appid",
                   IA.IdsOf("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App")),
            IA.App("Visual Studio Code", r"{6D809377-6AF0-444B-8957-A3773F02200E}\Microsoft VS Code\Code.exe",
                   "appid", IA.IdsOf(r"{6D809377-6AF0-444B-8957-A3773F02200E}\Microsoft VS Code\Code.exe")),
            IA.App("Photos", "Microsoft.Windows.Photos_8wekyb3d8bbwe!App", "appid",
                   IA.IdsOf("Microsoft.Windows.Photos_8wekyb3d8bbwe!App")),
            IA.App("Notepad", "Microsoft.WindowsNotepad_8wekyb3d8bbwe!App", "appid",
                   IA.IdsOf("Microsoft.WindowsNotepad_8wekyb3d8bbwe!App")),
            IA.App("Blender 4.2", r"C:\Users\me\Desktop\Blender 4.2.lnk", "path", IA.IdsOf("Blender 4.2"))]

    def setUp(self):
        IA.Forget()
        p = mock.patch.object(IA, "Reader", lambda: list(self.APPS))
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(IA.Forget)

    def TestMatchingByShape(self):
        self.assertEqual(IA.Find("calculator").name, "Calculator")
        self.assertEqual(IA.Find("CalculatorApp.exe").name, "Calculator")     # a file name a model saw
        self.assertEqual(IA.Find("blender").name, "Blender 4.2")
        self.assertEqual(IA.Find("code").name, "Visual Studio Code")          # its identity
        self.assertIsNone(IA.Find("photoshop"))                               # not "Photos"
        self.assertIsNone(IA.Find("Taschenrechner"))                          # another language: by meaning

    def TestMatchingByMeaningAcrossLanguages(self):
        meanings = {"taschenrechner": "Calculator", "calculadora": "Calculator",
                    "hesap makinesi": "Calculator", "vs code": "Visual Studio Code",
                    "not defteri": "Notepad"}
        asked = []

        def Model(prompt):
            asked.append(prompt)
            said = prompt.split("ASKED FOR: ", 1)[1].split("\n", 1)[0].strip().lower()
            return {"name": meanings.get(said, "")}
        with mock.patch.object(IA, "AskModel", Model):
            for said, name in meanings.items():
                self.assertEqual(IA.FindByMeaning(said).name, name, said)
            self.assertIsNone(IA.FindByMeaning("a flight simulator"))
        self.assertIn("Calculator", asked[0])                                 # the system's own list is shown

    def TestAnAnswerNotOnTheListIsNotTaken(self):
        with mock.patch.object(IA, "AskModel", lambda p: {"name": "Calculator Pro"}):
            self.assertIsNone(IA.FindByMeaning("taschenrechner"))
        with mock.patch.object(IA, "AskModel", lambda p: None):
            self.assertIsNone(IA.FindByMeaning("taschenrechner"))

    def TestIdsDropNoise(self):
        self.assertEqual(IA.IdsOf("Microsoft.WindowsCalculator_8wekyb3d8bbwe!App"),
                         ["microsoft", "windowscalculator"])


class TestOpenApp(unittest.TestCase):
    def setUp(self):
        IA.Forget()
        apps = TestInstalledApps.APPS
        for p in (mock.patch.object(IA, "Reader", lambda: list(apps)),
                  mock.patch.object(OpenApp, "_SYSTEM", "Windows"),
                  mock.patch.object(OpenApp.shutil, "which", lambda name: None),
                  mock.patch.object(OpenApp, "RaiseListed", lambda name: False),
                  mock.patch.object(OpenApp.AppIdentity, "running", lambda *a, **k: []),
                  mock.patch.object(OpenApp.threading, "Thread")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(IA.Forget)

    def TestANameInAnotherLanguageOpensTheListedProgram(self):
        with mock.patch.object(IA, "AskModel", lambda p: {"name": "Calculator"}):
            out = OpenApp.open_app({"app_name": "Taschenrechner"})
        self.assertTrue(out.startswith("status=started"), out)
        self.assertIn("app=Calculator", out)
        args = OpenApp.threading.Thread.call_args.kwargs["args"]
        self.assertEqual(args[1], "Calculator")

    def TestNotInstalledIsSaidAtOnceAndNothingStarts(self):
        with mock.patch.object(IA, "AskModel", lambda p: {"name": ""}):
            out = OpenApp.open_app({"app_name": "Flight Simulator 2031"})
        self.assertTrue(out.startswith("status=failed"), out)
        self.assertIn("Never open a different program", out)
        OpenApp.threading.Thread.assert_not_called()

    def TestAListedAppAlreadyOnTheTaskbarIsRaisedNotDuplicated(self):
        with mock.patch.object(OpenApp, "RaiseListed", lambda name: name == "Notepad"):
            out = OpenApp.open_app({"app_name": "notepad"})
        self.assertTrue(out.startswith("status=done"), out)
        self.assertIn("already_running=true", out)
        OpenApp.threading.Thread.assert_not_called()

    def TestLaunchUsesTheListNotTheSearchBox(self):
        launched = []
        with mock.patch.object(IA, "Launch", lambda app: launched.append(app.name) or True), \
                mock.patch.object(OpenApp, "DesktopSearch", lambda name: self.fail("typed into Start")):
            self.assertTrue(OpenApp.LaunchWindows("Calculator"))
            self.assertFalse(OpenApp.LaunchWindows("Not A Program"))
        self.assertEqual(launched, ["Calculator"])


class TestNumbersReachTheAction(unittest.TestCase):
    def TestNumberParsing(self):
        self.assertEqual([CS.Number(v) for v in (40, 40.4, "40", "40%", "%40", "abc", None, True)],
                         [40, 40, 40, 40, 40, None, None, None])
        self.assertEqual((CS.StepOf(None), CS.StepOf("30"), CS.StepOf("-500")), (10, 30, 100))
        self.assertEqual((CS.TimesOf(None), CS.TimesOf("3"), CS.TimesOf(None, "4"), CS.TimesOf(99)), (1, 3, 4, 20))

    def TestScrollIsCountedInNotches(self):
        self.assertEqual(CS.NotchesOf(None), 5)
        self.assertEqual(CS.NotchesOf("3"), 3)
        self.assertEqual(CS.NotchesOf(500), 4)                       # the old Windows-unit default
        self.assertEqual(CS.WheelUnits(3, "Windows"), 360)           # pyautogui: 1/120 notch on Windows
        self.assertEqual(CS.WheelUnits(3, "Linux"), 3)
        self.assertEqual(CS.WheelUnits(3, "Darwin"), 3)

    def _Settings(self, params, **patches):
        fake = mock.MagicMock()
        with mock.patch.object(CS, "pyautogui", fake), mock.patch.object(CS, "PushUndo", lambda *a: None):
            ctx = [mock.patch.object(CS, k, v) for k, v in patches.items()]
            for c in ctx:
                c.start()
            try:
                return CS.computer_settings(params), fake
            finally:
                for c in ctx:
                    c.stop()

    def TestScrollSendsWholeNotches(self):
        out, fake = self._Settings({"action": "scroll_down", "value": "3"}, _OS="Windows")
        fake.scroll.assert_called_once_with(-360)
        self.assertIn("notches=3", out)

    def TestVolumeUpByTheAmountSaid(self):
        reads = iter([40, 40, 70])
        set_to = []
        out, fake = self._Settings({"action": "volume_up", "value": "30"},
                                   VolumeGet=lambda: next(reads), VolumeSet=set_to.append)
        self.assertEqual(set_to, [70])
        self.assertTrue(out.startswith("status=done"), out)
        fake.press.assert_not_called()                               # no volume keys pressed

    def TestVolumeDownDefaultsToTen(self):
        reads = iter([40, 40, 30])
        set_to = []
        self._Settings({"action": "volume_down"}, VolumeGet=lambda: next(reads), VolumeSet=set_to.append)
        self.assertEqual(set_to, [30])

    def TestAMissingLevelIsAQuestion(self):
        set_to = []
        out, _ = self._Settings({"action": "volume_set"}, VolumeSet=set_to.append)
        self.assertTrue(out.startswith("status=ask"), out)
        self.assertEqual(set_to, [])
        out, _ = self._Settings({"action": "brightness_set"}, BrightnessSet=set_to.append)
        self.assertTrue(out.startswith("status=ask"), out)

    def TestBrightnessSetIsReadBack(self):
        reads = iter([30, 70])
        set_to = []
        out, _ = self._Settings({"action": "brightness_set", "value": "70%"},
                                BrightnessGet=lambda: next(reads), BrightnessSet=set_to.append)
        self.assertEqual(set_to, [70])
        self.assertIn("brightness=70", out)
        reads = iter([None, None])
        out, _ = self._Settings({"action": "brightness_set", "value": "70"},
                                BrightnessGet=lambda: next(reads), BrightnessSet=lambda v: None)
        self.assertTrue(out.startswith("status=unverified"), out)

    def TestKeysRepeat(self):
        out, fake = self._Settings({"action": "press_key", "value": "right", "times": "4"})
        self.assertEqual(fake.press.call_count, 4)
        out, fake = self._Settings({"action": "zoom_in", "times": "3"}, _OS="Windows")
        self.assertEqual(fake.hotkey.call_count, 3)
        self.assertIn("times=3", out)

    def TestMediaKeys(self):
        for action, key in (("media_play_pause", "playpause"), ("media_next", "nexttrack"),
                            ("media_previous", "prevtrack"), ("media_stop", "stop")):
            _, fake = self._Settings({"action": action}, _OS="Windows")
            fake.press.assert_called_once_with(key)

    def TestWindowActionsGoToWindowControl(self):
        got = []
        with mock.patch.object(WC, "window_control", lambda p: got.append(p) or "status=done"):
            out, fake = self._Settings({"action": "minimize"}, _OS="Windows")
        self.assertEqual(got, [{"action": "minimize", "app": ""}])
        fake.hotkey.assert_not_called()                              # no Win+Down to whatever has focus

    def TestDescriptionsFindTheNewActions(self):
        self.assertEqual(CS.DetectAction("set the brightness to 40"), {"action": "brightness_set", "value": 40})
        self.assertEqual(CS.DetectAction("next song")["action"], "media_next")
        self.assertEqual(CS.DetectAction("set volume to 30"), {"action": "volume_set", "value": 30})


class TestFastCommandsForTheNewActions(unittest.TestCase):
    def Tool(self, text):
        m = Find(text)
        return None if m is None else (m.tool, m.args)

    def TestCases(self):
        cases = {
            "unmute": ("computer_settings", {"action": "unmute"}),
            "minimise this window": ("window_control", {"action": "minimize"}),
            "minimize spotify": ("window_control", {"action": "minimize", "app": "Spotify"}),
            "snap to the left": ("window_control", {"action": "snap_left"}),
            "snap chrome right": ("window_control", {"action": "snap_right", "app": "Chrome"}),
            "move this window to the other monitor": ("window_control", {"action": "move_to_monitor",
                                                                         "monitor": "next"}),
            "move spotify to monitor 2": ("window_control", {"action": "move_to_monitor", "app": "Spotify",
                                                             "monitor": "2"}),
            "close everything except spotify and chrome": ("window_control", {"action": "close_others",
                                                                              "keep": ["Spotify", "Chrome"]}),
            "next song": ("computer_settings", {"action": "media_next"}),
            "pause the music": ("computer_settings", {"action": "media_play_pause"}),
            "zoom in three times": ("computer_settings", {"action": "zoom_in", "times": "3"}),
            "scroll down 3": ("computer_settings", {"action": "scroll_down", "value": "3"}),
            "set brightness to 70": ("computer_settings", {"action": "brightness_set", "value": "70"}),
            "turn the volume up by 20": ("computer_settings", {"action": "volume_up", "value": "20"}),
            "minimize everything": ("computer_settings", {"action": "show_desktop"}),
        }
        for text, want in cases.items():
            self.assertEqual(self.Tool(text), want, text)

    def TestStillLeftToTheModel(self):
        for text in ("volume up 10", "restore", "minimize all windows", "screenshot 3 times",
                     "close all except my email", "snap the website left"):
            self.assertIsNone(Find(text), text)

    def TestCloseOthersReply(self):
        m = Find("close everything except spotify")
        self.assertEqual(m.reply("[CONFIRMATION_PENDING] I have put..."), "It's waiting for you to confirm on screen.")


if __name__ == "__main__":
    unittest.main()
