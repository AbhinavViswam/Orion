"""Routines (System/Routines, Actions/Routines.py): scheduling math, lateness, quiet
hours, migration from the old fixed schedules, and the routines tool. Nothing here
touches Config/Routines.json: every engine works on a temp file with a fake clock."""
import json
import shutil
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import Tests.Helpers  # noqa: F401  (puts Orion on sys.path)
from System.Routines import Desktop, Rules as R
from System.Routines.Engine import GRACE, STARTUP_WINDOW, RoutineEngine

MON = datetime(2026, 1, 5, 8, 0)        # a Monday


class FakeHost:
    def __init__(self):
        self.ready, self.idle = True, 3600.0
        self.said, self.prompts, self.tasks, self.builtins, self.logs = [], [], [], [], []

    def Ready(self):
        return self.ready

    def IdleSeconds(self):
        return self.idle

    def Say(self, text):
        self.said.append(text)

    def Prompt(self, text):
        self.prompts.append(text)

    def StartTask(self, text, agent, minutes):
        self.tasks.append((text, agent, minutes))

    def Builtin(self, name, options):
        self.builtins.append(name)

    def Log(self, text):
        self.logs.append(text)


class _EngineCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.now = [MON.timestamp()]
        self.mono = [1000.0]
        self.host = FakeHost()
        self.eng = self.Make()

    def Make(self, path=None):
        return RoutineEngine(path or self.tmp / "Routines.json", self.host, clock=lambda: self.now[0],
                             mono=lambda: self.mono[0], log=lambda *_: None, autostart=False)

    def At(self, dt: datetime):
        self.now[0] = dt.timestamp()


# ── when a rule fires ────────────────────────────────────────────────────────

class TestRules(unittest.TestCase):
    def TestWeeklyWeekdaysSkipTheWeekend(self):
        rule = {"type": "weekly", "time": "08:30", "days": [1, 2, 3, 4, 5]}
        self.assertEqual(R.NextFire(rule, MON), MON.replace(hour=8, minute=30))
        fri = MON + timedelta(days=4, hours=1)                         # Friday 09:00
        self.assertEqual(R.NextFire(rule, fri), datetime(2026, 1, 12, 8, 30))    # next Monday

    def TestWeeklyIsStrictlyAfter(self):
        rule = {"type": "weekly", "time": "08:00"}
        self.assertEqual(R.NextFire(rule, MON), MON + timedelta(days=1))

    def TestMonthlyLastDayAndYearEnd(self):
        rule = {"type": "monthly", "day": 31, "time": "09:00"}
        self.assertEqual(R.NextFire(rule, datetime(2026, 2, 3)), datetime(2026, 2, 28, 9, 0))
        self.assertEqual(R.NextFire(rule, datetime(2026, 12, 31, 10)), datetime(2027, 1, 31, 9, 0))

    def TestOncePastIsNone(self):
        rule = {"type": "once", "at_ts": (MON - timedelta(minutes=1)).timestamp()}
        self.assertIsNone(R.NextFire(rule, MON))
        rule = {"type": "once", "at_ts": (MON + timedelta(hours=2)).timestamp()}
        self.assertEqual(R.NextFire(rule, MON), MON + timedelta(hours=2))

    def TestEveryNBetweenTwoTimes(self):
        rule = {"type": "interval", "minutes": 30, "start": "09:00", "end": "17:00"}
        self.assertEqual(R.NextFire(rule, MON), MON.replace(hour=9))                 # before the window
        self.assertEqual(R.NextFire(rule, MON.replace(hour=9, minute=10)), MON.replace(hour=9, minute=30))
        self.assertEqual(R.NextFire(rule, MON.replace(hour=16, minute=40)), MON.replace(hour=17))
        self.assertEqual(R.NextFire(rule, MON.replace(hour=17, minute=1)),
                         (MON + timedelta(days=1)).replace(hour=9))               # after: tomorrow

    def TestEveryNOnlyOnItsDays(self):
        rule = {"type": "interval", "minutes": 60, "start": "10:00", "end": "12:00", "days": [3]}
        self.assertEqual(R.NextFire(rule, MON), datetime(2026, 1, 7, 10, 0))          # Wednesday

    def TestEveryNWindowCrossingMidnight(self):
        rule = {"type": "interval", "minutes": 30, "start": "22:00", "end": "02:00"}
        self.assertEqual(R.NextFire(rule, datetime(2026, 1, 6, 1, 10)), datetime(2026, 1, 6, 1, 30))
        self.assertEqual(R.NextFire(rule, datetime(2026, 1, 6, 2, 10)), datetime(2026, 1, 6, 22, 0))
        self.assertEqual(R.NextFire(rule, datetime(2026, 1, 6, 23, 50)), datetime(2026, 1, 7, 0, 0))

    def TestRuleFromArgs(self):
        self.assertEqual(R.RuleFromArgs({"time": "8:30", "days": [1, 2, 3, 4, 5]}),
                         {"type": "weekly", "time": "08:30", "days": [1, 2, 3, 4, 5]})
        self.assertEqual(R.RuleFromArgs({"every_minutes": 20, "between": "08:00 - 23:00"})["start"], "08:00")
        with self.assertRaises(ValueError):
            R.RuleFromArgs({"every_minutes": 2})
        with self.assertRaises(ValueError):
            R.RuleFromArgs({"monthly_day": 3})
        with self.assertRaises(ValueError):
            R.RuleFromArgs({"at": "tomorrow"})
        self.assertEqual(R.RuleFromArgs({"at": "2026-01-05 09:15"})["at_ts"], MON.replace(hour=9, minute=15).timestamp())


class TestQuietHoursWindow(unittest.TestCase):
    def TestCrossingMidnight(self):
        w = "23:00-07:00"
        for hm, quiet in (((23, 0), True), ((23, 30), True), ((2, 0), True), ((6, 59), True),
                          ((7, 0), False), ((12, 0), False), ((22, 59), False)):
            self.assertEqual(R.InWindow(w, MON.replace(hour=hm[0], minute=hm[1])), quiet, hm)

    def TestSameDayEmptyAndEqual(self):
        self.assertTrue(R.InWindow("13:00-15:00", MON.replace(hour=14)))
        self.assertFalse(R.InWindow("13:00-15:00", MON.replace(hour=15)))
        self.assertFalse(R.InWindow("", MON))
        self.assertFalse(R.InWindow("10:00-10:00", MON.replace(hour=10)))


# ── the engine: late on purpose, quiet hours, triggers ───────────────────────

class TestLateness(_EngineCase):
    def Due(self, kind, late_s, ready=True, **kw):
        due = MON + timedelta(hours=1)
        self.At(MON)
        r = self.eng.Add(name=kind, kind=kind, text="do it", trigger={"type": "time", "rule": {
            "type": "once", "at_ts": due.timestamp()}}, **kw)
        self.host.ready = ready
        self.At(due + timedelta(seconds=late_s))
        return r

    def TestReminderWaitsWhileBusyThenRings(self):
        r = self.Due("say", 3600, ready=False)
        self.eng.Tick()
        self.assertEqual(self.host.said, [])
        self.assertIsNotNone(self.eng.Get(r["id"]))                  # still waiting, within 2 h
        self.host.ready = True
        self.eng.Tick()
        self.assertEqual(self.host.said, ["do it"])
        self.assertIsNone(self.eng.Get(r["id"]))                     # a one-off that happened is gone

    def TestReminderTooLateIsSkippedAndLogged(self):
        r = self.Due("say", GRACE["say"] + 60)
        self.eng.Tick()
        self.assertEqual(self.host.said, [])
        self.assertIsNone(self.eng.Get(r["id"]))
        self.assertTrue(any("skipped" in line for line in self.host.logs))

    def TestInstructionGraceIs45Minutes(self):
        self.Due("prompt", 44 * 60)
        self.eng.Tick()
        self.assertEqual(len(self.host.prompts), 1)
        self.host.prompts.clear()
        self.Due("prompt", 46 * 60)
        self.eng.Tick()
        self.assertEqual(self.host.prompts, [])

    def TestTaskNeedsNobodyAndWaitsSixHours(self):
        self.Due("task", 5 * 3600, ready=False)
        self.eng.Tick()
        self.assertEqual(len(self.host.tasks), 1)
        self.Due("task", 6 * 3600 + 60, ready=False)
        self.eng.Tick()
        self.assertEqual(len(self.host.tasks), 1)

    def TestDoesNotCutInRightAfterTheUserSpoke(self):
        self.Due("say", 10)
        self.host.idle = 3
        self.eng.Tick()
        self.assertEqual(self.host.said, [])
        self.host.idle = 30
        self.eng.Tick()
        self.assertEqual(self.host.said, ["do it"])

    def TestWeeklyMissedWhileOffMovesToNextTime(self):
        r = self.eng.Add(name="w", kind="say", text="hi", trigger={"type": "time", "rule": {
            "type": "weekly", "time": "09:00"}})
        self.At(MON + timedelta(days=2, hours=3))                    # off for two days: Wed 11:00
        self.eng.Tick()
        self.assertEqual(self.host.said, [])
        self.assertEqual(self.eng.Get(r["id"])["next_ts"], datetime(2026, 1, 8, 9, 0).timestamp())


class TestQuietHoursInEngine(_EngineCase):
    def setUp(self):
        super().setUp()
        self.eng.SetQuietHours("23:00-07:00")

    def TestUnpromptedHeldBackButExactTimeRings(self):
        at = MON.replace(hour=6, minute=30)
        quiet = self.eng.Add(name="news", kind="prompt", text="news", quiet=True,
                             trigger={"type": "time", "rule": {"type": "interval", "minutes": 30}})
        rem = self.eng.Add(name="wake", kind="say", text="wake up",
                           trigger={"type": "time", "rule": {"type": "once", "at_ts": (at + timedelta(days=1)).timestamp()}})
        self.At(at + timedelta(days=1, seconds=5))
        self.eng.Tick()
        self.assertEqual(self.host.said, ["wake up"])
        self.assertEqual(self.host.prompts, [])
        self.assertIn("quiet hours", self.eng.Get(quiet["id"])["last_result"])
        self.assertIsNone(self.eng.Get(rem["id"]))

    def TestIdleCheckInHeldInQuietHoursAndCooldown(self):
        self.eng.Add(name="Check-in", kind="builtin", builtin="checkin", system=True,
                     trigger={"type": "idle", "minutes": 15, "cooldown": 20})
        self.At(MON.replace(hour=23, minute=30))
        self.eng.Tick()
        self.assertEqual(self.host.builtins, [])
        self.At(MON.replace(hour=10))
        self.eng.Tick()
        self.assertEqual(self.host.builtins, ["checkin"])
        self.mono[0] += 10 * 60
        self.eng.Tick()
        self.assertEqual(self.host.builtins, ["checkin"])            # cooldown 20 min
        self.mono[0] += 11 * 60
        self.eng.Tick()
        self.assertEqual(self.host.builtins, ["checkin", "checkin"])
        self.host.idle = 60
        self.mono[0] += 30 * 60
        self.eng.Tick()
        self.assertEqual(len(self.host.builtins), 2)                 # user spoke a minute ago

    def TestSettingQuietHours(self):
        self.assertEqual(self.eng.SetQuietHours("22.30 - 6"), "22:30-06:00")
        self.assertEqual(self.eng.SetQuietHours(""), "")
        with self.assertRaises(ValueError):
            self.eng.SetQuietHours("10:00-10:00")


class TestStartup(_EngineCase):
    def TestOncePerRunWhenReady(self):
        self.eng.Add(name="Opening briefing", kind="builtin", builtin="briefing", system=True,
                     trigger={"type": "startup"})
        self.eng.Tick()
        self.assertEqual(self.host.builtins, [])                     # not connected yet
        self.host.ready = False
        self.eng.SessionStarted()
        self.eng.Tick()
        self.assertEqual(self.host.builtins, [])
        self.host.ready = True
        self.eng.Tick()
        self.eng.SessionStarted()                                    # a reconnect is not a new morning
        self.eng.Tick()
        self.assertEqual(self.host.builtins, ["briefing"])

    def TestSkippedWhenNeverReady(self):
        r = self.eng.Add(name="b", kind="builtin", builtin="briefing", system=True, trigger={"type": "startup"})
        self.host.ready = False
        self.eng.SessionStarted()
        self.mono[0] += STARTUP_WINDOW + 1
        self.eng.Tick()
        self.host.ready = True
        self.eng.Tick()
        self.assertEqual(self.host.builtins, [])
        self.assertIn("skipped", self.eng.Get(r["id"])["last_result"])


class TestStore(_EngineCase):
    def TestSurvivesARestart(self):
        r = self.eng.Add(name="x", kind="say", text="x", trigger={"type": "time", "rule": {
            "type": "weekly", "time": "10:00"}})
        again = self.Make()
        self.assertEqual(again.Get(r["id"])["text"], "x")

    def TestBrokenFileRaisesSoTheOldSchedulesRun(self):
        bad = self.tmp / "Bad.json"
        bad.write_text("{not json", encoding="utf-8")
        with self.assertRaises(Exception):
            self.Make(bad)
        bad.write_text(json.dumps({"routines": [{"name": "no id"}]}), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.Make(bad)

    def TestBuiltinCanBeSwitchedOffNotDeleted(self):
        r = self.eng.Add(name="c", kind="builtin", builtin="checkin", system=True, trigger={"type": "idle"})
        with self.assertRaises(ValueError):
            self.eng.Remove(r["id"])
        self.assertFalse(self.eng.Update(r["id"], enabled=False)["enabled"])


# ── migration from the old fixed schedules ───────────────────────────────────

class TestMigration(_EngineCase):
    def Script(self, when: datetime, message: str, tail="abc123"):
        name = f"ORIONReminder_{when.strftime('%Y%m%d_%H%M%S')}_{tail}"
        from Actions.Reminder import WriteNotifyScript
        with mock.patch("Actions.Reminder.ScriptsDir", lambda: self.tmp):
            WriteNotifyScript(name, message, "windows")
        return name

    def TestBuiltinsQuietHoursAndRemindersCarryOver(self):
        future = datetime.now().replace(microsecond=0) + timedelta(days=2)
        task = self.Script(future, "Call the dentist")
        self.Script(datetime.now() - timedelta(days=1), "already fired", tail="def456")
        Desktop.Migrate(self.eng, brief_enabled=False, scripts_dir=self.tmp)
        by = {r.get("builtin"): r for r in self.eng.List()}
        self.assertFalse(by["briefing"]["enabled"])                  # the Morning brief switch was off
        self.assertEqual(by["briefing"]["trigger"], {"type": "startup"})
        self.assertEqual(by["briefing"]["options"]["news_topic"], "top world news today")
        self.assertEqual(by["checkin"]["trigger"], {"type": "idle", "minutes": 15, "cooldown": 20})
        self.assertEqual(len(by["checkin"]["options"]["focuses"]), 3)
        self.assertTrue(by["checkin"]["quiet"] and by["news_watch"]["quiet"])
        self.assertEqual(by["news_watch"]["trigger"]["rule"]["minutes"], 30)
        self.assertEqual(self.eng.QuietHours(), "23:00-07:00")      # Talk.py's night
        rem = [r for r in self.eng.List() if r.get("source") == "reminder"]
        self.assertEqual([(r["text"], r["options"]["task"]) for r in rem], [("Call the dentist", task)])
        self.assertEqual(rem[0]["next_ts"], future.timestamp())
        self.assertFalse(rem[0]["quiet"])                            # an exact time rings in quiet hours

    def TestMigrationMergesAndRunsOnce(self):
        self.eng.Add(name="Mine", kind="builtin", builtin="checkin", system=True, trigger={"type": "idle", "minutes": 5})
        Desktop.Migrate(self.eng, brief_enabled=True)
        Desktop.Migrate(self.eng, brief_enabled=True)
        names = [r.get("builtin") for r in self.eng.List()]
        self.assertEqual(sorted(names), ["briefing", "checkin", "news_watch"])
        self.assertEqual(self.eng.FindBuiltin("checkin")["trigger"]["minutes"], 5)   # left alone
        self.eng.SetQuietHours("")
        self.assertTrue(self.eng.seeded)
        Desktop.Migrate(self.eng, brief_enabled=True)
        self.assertEqual(self.eng.QuietHours(), "")                 # turned off stays off

    def TestAReminderIsAddedOnce(self):
        at = (MON + timedelta(hours=3)).timestamp()
        self.assertIsNotNone(Desktop.AddReminder(self.eng, "stretch", at, "ORIONReminder_x"))
        self.assertIsNone(Desktop.AddReminder(self.eng, "stretch", at, "ORIONReminder_x"))
        self.assertEqual(len(self.eng.List()), 1)


# ── the routines tool ────────────────────────────────────────────────────────

class TestTool(_EngineCase):
    def setUp(self):
        super().setUp()
        Desktop.Migrate(self.eng, brief_enabled=True)
        p = mock.patch.object(Desktop, "_engine", self.eng)
        p.start()
        self.addCleanup(p.stop)
        from Actions.Routines import routines
        self.T = routines

    def TestEveryWeekdayAt0830(self):
        out = self.T({"action": "add", "kind": "prompt", "text": "tell me the weather and my agenda",
                      "time": "08:30", "days": [1, 2, 3, 4, 5]})
        self.assertTrue(out.startswith("status=done"), out)
        r = [r for r in self.eng.List() if r["kind"] == "prompt"][0]
        self.assertEqual(r["trigger"]["rule"], {"type": "weekly", "time": "08:30", "days": [1, 2, 3, 4, 5]})
        self.assertEqual(r["next_ts"], MON.replace(minute=30).timestamp())

    def TestTurnTheCheckInOff(self):
        out = self.T({"action": "update", "name": "check-in", "enabled": False})
        self.assertTrue(out.startswith("status=done"), out)
        self.assertFalse(self.eng.FindBuiltin("checkin")["enabled"])

    def TestBriefingAboutTechnology(self):
        with mock.patch.object(Desktop, "MirrorBriefSwitch"):
            out = self.T({"action": "update", "builtin": "briefing", "news_topic": "technology"})
        self.assertTrue(out.startswith("status=done"), out)
        self.assertEqual(self.eng.FindBuiltin("briefing")["options"]["news_topic"], "technology")
        self.assertEqual(Desktop.BuiltinOptions("briefing")["news_topic"], "technology")

    def TestListAndQuietHours(self):
        self.assertTrue(self.T({"action": "quiet_hours", "between": "22:00-06:30"}).startswith("status=done"))
        listing = self.T({"action": "list"})
        self.assertIn("Check-in", listing)
        self.assertIn("quiet hours: 22:00-06:30", listing)

    def TestAsksWhatKindAndFailsWithoutWhen(self):
        self.assertTrue(self.T({"action": "add", "text": "x", "time": "09:00"}).startswith("status=ask"))
        self.assertTrue(self.T({"action": "add", "kind": "say", "text": "x"}).startswith("status=failed"))

    def TestNoEngineSaysSo(self):
        with mock.patch.object(Desktop, "_engine", None):
            self.assertTrue(self.T({"action": "list"}).startswith("status=failed"))


# ── the host: background tasks, private mode, Talk's night ───────────────────

class TestHostAndTalk(unittest.TestCase):
    def TestTaskEngineMissingSaysItCouldNotStart(self):
        import sys
        from System.Routines.Host import OrionHost
        live = mock.Mock()
        live.session = object()
        with mock.patch.dict(sys.modules, {"System.Tasks": None}):
            with self.assertRaises(RuntimeError):
                OrionHost(live).StartTask("research AI news", "researcher", 15)
        self.assertIn("could not start", live.PluginSay.call_args[0][0])

    def TestTaskEngineIsCalledWithItsSignature(self):
        import sys
        import types as T
        from System.Routines.Host import OrionHost
        fake = T.ModuleType("System.Tasks")
        fake.StartTask = mock.Mock(return_value="started t1")
        with mock.patch.dict(sys.modules, {"System.Tasks": fake}):
            OrionHost(mock.Mock()).StartTask("research", "researcher", 15)
        fake.StartTask.assert_called_once_with("research", agent="researcher", minutes=15)

    def TestPrivateModeReadsAReminderOnTheLaptop(self):
        from System.Routines.Host import OrionHost
        live = mock.Mock()
        with mock.patch("Brain.Privacy.Active", return_value=True), \
                mock.patch("Brain.Privacy.SayPrivately", return_value=True) as said:
            OrionHost(live).Say("take the pills")
        said.assert_called_once_with("take the pills")
        live.PluginSay.assert_not_called()

    def TestTalkNightFollowsQuietHours(self):
        from System import Talk
        eng = mock.Mock()
        eng.QuietHours.return_value = "21:00-06:00"
        with mock.patch.object(Desktop, "_engine", eng):
            self.assertTrue(Talk.Night(MON.replace(hour=21, minute=30)))
            eng.QuietHours.return_value = ""
            self.assertFalse(Talk.Night(MON.replace(hour=2)))         # quiet hours turned off
        with mock.patch.object(Desktop, "_engine", None):
            self.assertTrue(Talk.Night(MON.replace(hour=23, minute=30)))   # the old fixed night


if __name__ == "__main__":
    unittest.main()
