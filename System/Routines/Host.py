"""
System/Routines/Host.py — how the routine engine reaches a running Orion.

`live` is Main.OrionLive (tests pass a stand-in). Everything is said through
live.PluginSay, the thread-safe channel plugins use, so it works with Gemini Live
and with the laptop's own brain alike.

Private mode (Brain/Privacy.py): while it is active a fixed reminder is read out in
Orion's own voice on the laptop and never goes to Gemini; the check-in's memory
snapshot is already filtered by Privacy.ForGemini (Actions/Proactive.py).
"""
from __future__ import annotations

import threading
import time

REMINDER = ("[REMINDER — the user asked earlier to be reminded of this now]\n{text}\n"
            "Remind them now, briefly, in the language they speak with you. Do not call any tools.")


class OrionHost:
    def __init__(self, live):
        self.live = live

    # ── can something be said now ───────────────────────────────────────────
    def Ready(self) -> bool:
        live = self.live
        if not getattr(live, "session", None) or not getattr(live, "_loop", None):
            return False
        if getattr(live, "_talking", False):            # Orion and Ryu talking out loud
            return False
        together = getattr(live, "_together", None)
        if together is not None and getattr(together, "call_muted", False):
            return False                                 # the user is on a phone call
        lock = getattr(live, "_speaking_lock", None)
        if lock is not None:
            with lock:
                if getattr(live, "_is_speaking", False):
                    return False
        tail = getattr(live, "TailActive", None)
        if callable(tail) and tail():
            return False
        try:                                             # nothing said to an empty, locked laptop
            from System.Talk import Locked
            if Locked():
                return False
        except Exception:
            pass
        return True

    def IdleSeconds(self) -> float:
        last = getattr(self.live, "_last_user_speech", None)
        return time.monotonic() - last if last is not None else 0.0

    # ── saying and doing ────────────────────────────────────────────────────
    def Say(self, text: str) -> None:
        try:
            from Brain import Privacy
            if Privacy.Active() and Privacy.SayPrivately(text):
                return
        except Exception:
            pass
        self._Need()
        self.live.PluginSay(REMINDER.format(text=text))

    def Prompt(self, text: str) -> None:
        self._Need()
        self.live.PluginSay(text)

    def StartTask(self, text: str, agent: str, minutes: int) -> None:
        try:
            from System.Tasks import StartTask
        except Exception as e:
            self.Log(f"SYS: Routine couldn't start the background task (no task engine: {e}).")
            if getattr(self.live, "session", None):
                self.live.PluginSay(f"[ROUTINE] Tell the user in one short sentence, in their language, that "
                                    f"the scheduled background task could not start: {text}")
            raise RuntimeError(f"background tasks are not available: {e}") from None
        result = StartTask(text, agent=agent or "general", minutes=int(minutes or 10))
        self.Log(f"SYS: Routine started a background task — {str(result)[:120]}")

    def Builtin(self, name: str, options: dict) -> None:
        if name == "briefing":
            self._Need()
            fn = getattr(self.live, "RoutineBriefing", None)
            if not callable(fn):
                raise RuntimeError("this Orion has no briefing")
            fn(options)
        elif name == "checkin":
            self._Need()
            self.CheckIn(options)
        elif name == "news_watch":
            threading.Thread(target=self.NewsWatch, daemon=True, name="Routine-news").start()
        else:
            raise ValueError(f"unknown built-in routine '{name}'")

    def Log(self, text: str) -> None:
        ui = getattr(self.live, "ui", None)
        write = getattr(ui, "WriteLog", None)
        if callable(write):
            write(text)
        else:
            print(text)

    def _Need(self) -> None:
        if not getattr(self.live, "session", None) or not getattr(self.live, "_loop", None):
            raise RuntimeError("Orion is not connected")

    # ── the built-ins that used to be Main.py's own loops ───────────────────
    def CheckIn(self, options: dict) -> None:
        """The proactive check-in (was Main.RunProactiveMode)."""
        from Actions.BackgroundMonitor import ListMonitors
        from Brain.Memory import LoadMemory
        proactive = getattr(self.live, "_proactive", None)
        if proactive is None:
            from Actions.Proactive import ProactiveEngine
            proactive = self.live._proactive = ProactiveEngine()
        proactive.MarkTriggered()
        log = getattr(self.live, "_session_log", None) or []
        focuses = [str(f) for f in (options.get("focuses") or []) if str(f).strip()] or None
        prompt = proactive.BuildPrompt(memory=LoadMemory(), monitors=ListMonitors() or None,
                                       recent_turns=log[-8:] or None, focuses=focuses)
        self.live.PluginSay(prompt)
        print("[ORION] Proactive check-in (routine).")

    def NewsWatch(self) -> None:
        """New headlines on the watched topics, said aloud (was Main.RunBackgroundMonitor)."""
        try:
            from Actions.BackgroundMonitor import CheckAll
            from Brain import Outcome
            from Brain.Memory import LoadMemory
            from System import AlertBus
            alerts = CheckAll()
            if not alerts:
                return
            lang_e = LoadMemory().get("identity", {}).get("language", {})
            lang = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
            for i, alert in enumerate(alerts):
                AlertBus.Alert("monitor", *AlertBus.MonitorText(alert))
                if not getattr(self.live, "session", None):
                    continue
                if i:
                    time.sleep(6)                    # a gap between consecutive alerts
                # Headlines come from the web: fenced like web_search results.
                self.live.PluginSay(f"{Outcome.Untrusted('web', str(alert))}\n\n"
                                    f"Inform the user about this development naturally in {lang}. "
                                    "One brief sentence only.")
                print("[ORION] Monitor alert sent (routine).")
        except Exception as e:
            print(f"[Monitor] ⚠️ Background check error: {e}")
