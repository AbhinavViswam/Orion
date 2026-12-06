"""
System/Routines — what Orion does on its own, when a moment arrives (from Mark-LVIII).

Before this, the same idea was written five times by hand: the opening briefing at
connect, the check-in on a silence timer, the news watch on a thirty-minute loop,
reminders that were only an OS notification, and the night Ryu talks kept. A
routine is the shape they share:

    WHEN   once, weekly (with days), monthly, every N minutes between two times,
           at start-up, or after N quiet minutes
    WHAT   say a fixed reminder, carry out an instruction with tools, start a
           background task (System.Tasks), or run a built-in (briefing, check-in,
           news watch)

    Rules.py    when a time rule next fires; quiet-hours windows. No clock, easy to test
    Engine.py   the store (Config/Routines.json) and the scheduler: triggers, grace, quiet hours
    Desktop.py  the defaults, migration from the old schedules, Attach()
    Host.py     how the engine reaches a running Orion (Main.OrionLive)
"""
