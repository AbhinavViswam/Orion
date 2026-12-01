"""Protocols (System/Protocols.py): said by name, ended with "off", one list with the phone merged the same way as
Ryu's (Protocol.kt), the fast-command hook, and the sync events through Together. No phone, Link or PC changes:
the file goes to a temp folder and the steps are stand-ins."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from System import FastCommands
from System import Protocols as P
from System import Together as T

BLACK = {"id": "p1", "name": "Black", "steps": [{"do": "volume", "value": 0, "on": "both"}], "both": True,
         "updated": 10, "deleted": False}
NIGHT_OFF = {"id": "p2", "name": "Night off", "steps": [{"do": "dnd_on", "on": "both"}], "both": True,
             "updated": 10, "deleted": False}


class _Temp(unittest.TestCase):
    def setUp(self):
        self.file = Path(tempfile.mkdtemp()) / "Protocols.json"
        self.patch = mock.patch.object(P, "FILE", self.file)
        self.patch.start()
        P._listeners.clear()

    def tearDown(self):
        self.patch.stop()
        P._listeners.clear()


class TestSaying(unittest.TestCase):
    LST = [BLACK, NIGHT_OFF]

    def Hit(self, s):
        return P.Match(s, self.LST, ("orion",))

    def TestSaidByNameRunsIt(self):
        for s in ("protocol black", "Protocol Black.", "code black", "black protocol", "Orion, protocol black please",
                  "activate protocol black", "engage code black", "hey orion run protocol black now"):
            hit = self.Hit(s)
            self.assertIsNotNone(hit, s)
            self.assertEqual(("p1", False), (hit[0]["id"], hit[1]), s)

    def TestOffPutsItBack(self):
        for s in ("protocol black off", "end protocol black", "stop code black", "disengage the black protocol",
                  "protocol black over", "cancel protocol black"):
            hit = self.Hit(s)
            self.assertIsNotNone(hit, s)
            self.assertTrue(hit[1], s)

    def TestANameEndingInOffIsStillThatName(self):
        self.assertEqual(("p2", False), (self.Hit("protocol night off")[0]["id"], self.Hit("protocol night off")[1]))
        self.assertTrue(self.Hit("protocol night off off")[1])

    def TestAnythingMoreIsNotIt(self):
        for s in ("black", "tell me about protocol black", "protocol blackout", "what is code black", "protocol",
                  "write some code black theme", "protocol red"):
            self.assertIsNone(self.Hit(s), s)

    def TestNamesLoseTheWord(self):
        self.assertEqual("Black", P.CleanName("Code Black"))
        self.assertEqual("House party", P.CleanName("House party protocol"))
        self.assertEqual("Protocol", P.CleanName("Protocol"))

    def TestStepsRunWhereTheyCan(self):
        self.assertTrue(P.RunsOn({"do": "volume", "on": "both"}, P.PC))
        self.assertFalse(P.RunsOn({"do": "volume", "on": "phone"}, P.PC))
        self.assertFalse(P.RunsOn({"do": "ringer_silent", "on": "both"}, P.PC))
        self.assertFalse(P.RunsOn({"do": "lock", "on": "both"}, P.PHONE))

    def TestProblemsAreFound(self):
        self.assertIsNone(P.Problem(BLACK))
        self.assertIsNotNone(P.Problem({**BLACK, "steps": []}))
        self.assertIsNotNone(P.Problem({**BLACK, "steps": [{"do": "volume", "value": 150}]}))
        self.assertIsNotNone(P.Problem({**BLACK, "steps": [{"do": "say", "text": ""}]}))
        self.assertIsNotNone(P.Problem({**BLACK, "id": "p9"}, [BLACK]))


class TestMerging(unittest.TestCase):
    def TestNewestOfEachWins(self):
        theirs = [{**BLACK, "updated": 20, "steps": [{"do": "mute", "on": "both"}]},
                  {"id": "p3", "name": "Red", "steps": [{"do": "lock", "on": "pc"}], "both": True, "updated": 5, "deleted": False}]
        merged, changed, behind = P.MergeLists([BLACK, NIGHT_OFF], theirs, 1_000)
        self.assertEqual({"p1", "p2", "p3"}, {p["id"] for p in merged})
        self.assertEqual("mute", next(p for p in merged if p["id"] == "p1")["steps"][0]["do"])
        self.assertTrue(changed and behind)

    def TestTheSameListsChangeNothing(self):
        _, changed, behind = P.MergeLists([BLACK, NIGHT_OFF], [NIGHT_OFF, BLACK], 1_000)
        self.assertFalse(changed or behind)

    def TestATieGoesTheSameWayOnBothSides(self):
        a, b = [BLACK], [{**BLACK, "steps": [{"do": "mute", "on": "both"}]}]
        self.assertEqual(P.MergeLists(a, b, 1_000)[0], P.MergeLists(b, a, 1_000)[0])

    def TestCanonicalMatchesThePhone(self):
        p = {"id": "x", "name": "Black", "both": True, "deleted": False,
             "steps": [{"do": "volume", "value": 0, "on": "both"}, {"do": "say", "text": "Hi", "on": "phone"}]}
        self.assertEqual("Black|true|false|volume,0,,both;say,,Hi,phone", P.Canonical(p))

    def TestOldDeletionsAreForgotten(self):
        gone = {**BLACK, "deleted": True, "steps": [], "updated": 30}
        merged, _, _ = P.MergeLists([BLACK], [gone], 1_000)
        self.assertTrue(merged[0]["deleted"])
        later, _, _ = P.MergeLists(merged, [], 30 + P.TOMBSTONE_MS + 1)
        self.assertEqual([], later)


class TestStore(_Temp):
    def TestSaveDeleteAndMerge(self):
        told = []
        P.OnEdit(lambda: told.append(1))
        saved = P.Save({"name": "Code Black", "steps": [{"do": "volume", "value": 0}]})
        self.assertEqual("Black", saved["name"])
        self.assertEqual("both", saved["steps"][0]["on"])
        self.assertEqual([saved["id"]], [p["id"] for p in P.All()])
        self.assertTrue(P.Delete(saved["id"]))
        self.assertEqual([], P.All())
        self.assertTrue(P.Everything()[0]["deleted"])          # kept as a tombstone for the phone
        self.assertEqual(2, len(told))
        n, behind = P.Merge([NIGHT_OFF])
        self.assertEqual(1, n)
        self.assertTrue(behind)                                 # the phone lacks the tombstone
        self.assertEqual(2, len(told))                          # a merge is not an edit to send back

    def TestRunDoesPcStepsAndTellsThePhone(self):
        P.Save(BLACK)
        told, done = [], []
        P.SetPhone(lambda p, off: told.append(off))
        with mock.patch.object(P, "_Step", lambda s: done.append(s["do"]) or (lambda: done.append("back"))):
            with mock.patch("threading.Thread") as th:
                th.side_effect = lambda target, args, **kw: mock.Mock(start=lambda: target(*args))
                line = P.Run({**BLACK, "steps": BLACK["steps"] + [{"do": "ringer_silent", "on": "phone"}]}, after_s=0)
        self.assertEqual("Protocol Black engaged.", line)
        self.assertEqual([False], told)
        self.assertEqual(["volume"], done)
        self.assertIn("put back", P.Off(BLACK))
        self.assertEqual(["volume", "back"], done)
        self.assertEqual([False, True], told)
        P.SetPhone(None)

    def TestFromThePhoneNothingGoesBack(self):
        told = []
        P.SetPhone(lambda p, off: told.append(off))
        with mock.patch.object(P, "_Steps", lambda *a: None):
            P.Run(BLACK, from_phone=True)
            P.Off(BLACK, from_phone=True)
        self.assertEqual([], told)
        P.SetPhone(None)


class TestFastCommand(_Temp):
    def TestSaidNameIsAFastCommand(self):
        P.Save(BLACK)
        with mock.patch.object(P, "PluginOn", lambda: True):
            m = FastCommands.Find("Orion, protocol black off", ("orion",))
            self.assertEqual(("protocols", {"action": "off", "name": "Black"}), (m.tool, m.args))
            self.assertEqual("Protocol Black off.", m.reply("Protocol Black off."))
            self.assertIsNone(FastCommands.Find("what is protocol black", ("orion",)))
        with mock.patch.object(P, "PluginOn", lambda: False):
            self.assertIsNone(FastCommands.Find("protocol black", ("orion",)))

    def TestThePluginRunsIt(self):
        from Plugins import Protocols as Plugin
        out = Plugin.run({"action": "create", "name": "Protocol Focus",
                          "steps": [{"do": "dnd_on"}, {"do": "lock"}, {"do": "ringer_silent"}]})
        self.assertTrue(out.startswith("Saved: Protocol Focus"), out)
        p = P.Find("focus")
        self.assertEqual(["both", "pc", "phone"], [s["on"] for s in p["steps"]])
        self.assertIn("Protocol Focus", Plugin.run({"action": "list"}))
        self.assertIn("isn't a step", Plugin.run({"action": "create", "name": "X", "steps": [{"do": "format"}]}))


class TestTogether(_Temp):
    def Together(self):
        sent = []
        live = mock.Mock()
        t = T.Together(live, send=lambda kind, **f: sent.append((kind, f)) or True)
        t.SendLater = lambda kind, **f: sent.append((kind, f))
        return t, sent

    def TestTheirListIsMergedAndOursGoesBack(self):
        P.Save(BLACK)
        t, sent = self.Together()
        with mock.patch.object(T, "On", lambda k: True):
            t.Handle({"type": "protocols_sync", "protocols": [NIGHT_OFF], "first": False})
        self.assertEqual({"p1", "p2"}, {p["id"] for p in P.All()})
        self.assertEqual("protocols_sync", sent[-1][0])        # the phone lacked Black: ours goes back
        self.assertEqual(2, len(sent[-1][1]["protocols"]))

    def TestAPhoneRunRunsHere(self):
        P.Save(BLACK)
        t, sent = self.Together()
        ran = []
        with mock.patch.object(T, "On", lambda k: True), mock.patch.object(P, "PluginOn", lambda: True), \
                mock.patch.object(P, "Run", lambda p, from_phone=False: ran.append((p["id"], from_phone)) or "ok"):
            t.Handle({"type": "protocol_run", "pid": "p1", "name": "Black", "off": False})
        self.assertEqual([("p1", True)], ran)

    def TestSwitchedOffNothingHappens(self):
        t, sent = self.Together()
        with mock.patch.object(T, "On", lambda k: k != "protocols"):
            t.Handle({"type": "protocols_sync", "protocols": [BLACK]})
        self.assertEqual([], P.All())


if __name__ == "__main__":
    unittest.main()
