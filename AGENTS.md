# Rules for AI agents working on Orion

Orion is a voice-first desktop assistant for Windows (Python 3.11+, PyQt6, Gemini Live). It was called
Ultron and Mark-LVI before. It works together with **Ryu** on the phone (`../Ryu`) through the laptop link
(`../pc-link`).

Read this whole file before changing anything. The owner's rules come first, and they are not suggestions.

---

## 1. The owner's rules

1. **Every feature is tested live.** A change isn't done until it has run in the real app. Passing
   `Tests.RunAll` is required, but it doesn't count as tested.
2. **Never start Orion, or any desktop app, yourself** to check your work. Compile, run the tests, then hand
   the owner short numbered steps to try it live. Read the logs and crash reports after they have.
3. **Build an installer, exe or package only when the owner asks for one.**
4. **Never commit, push, branch, merge, tag or rebase.** The owner does all git work themselves. Don't offer
   to either. You may read git (`status`, `diff`, `log`).
5. **Never download or install anything.** That covers `pip install`, `Setup.py` / `setup.bat`, Playwright
   browsers, models, voices and other files. If something is needed, stop, say exactly what is needed (package
   and version, or file and where it goes), and let the owner do it. That means no new packages in
   `requirements.txt` without asking first.
6. **Ask when you are unsure.** If a choice is the owner's to make (behaviour, wording, what to remove), ask
   before building it. Don't guess.
7. **Report honestly.** Keep "written", "tests pass" and "tested live by the owner" apart. If something failed
   or was skipped, say so.
8. **Never touch the owner's real data:** `Config/ApiKeys.json`, `Config/*.json`, `Brain/LongTerm.json`,
   `Brain/Usage.json` or anything else holding keys, memory or history. Don't read keys out, print them or
   send them anywhere.

## 2. How to run things

Always use the project's own virtual environment, `.venv` (Python 3.14). The `python` on PATH belongs to
another project and has the wrong packages.

```bat
.venv\Scripts\python.exe -m Tests.RunAll          :: all unit tests (must pass before you say done)
.venv\Scripts\python.exe -m Tests.RunAll --all    :: + the engine self-test
.venv\Scripts\python.exe -m py_compile Main.py    :: quick syntax check of one file
```

The tests save and restore the owner's keys and memory, so they are safe to run. Add tests for new logic in
`Tests/Test<Area>.py`. Test methods start with `Test`.

## 3. How the app runs

- `Main.py` holds the Gemini Live voice session on an asyncio loop in a background thread. The window
  (`Interface/Window.py`) lives on the **Qt main thread**. There is exactly one `QApplication`.
- Tools (`Actions/*.py`, `Plugins/*.py`) run on **worker threads**.
- **Tools must never create or touch a Qt widget** (no `QWidget`, `QDialog`, `QApplication`, `QThread`, …).
  It fails silently: nothing appears. To show something, call the thread-safe methods on `player` (the
  window object passed to every tool), such as `player.WriteLog(text)`, `player.ShowContent(title, text)` and
  `player.ShowVideo(...)`. If you need a new one, add it to `Window.py` as a signal-backed method.
- Never start a separate GUI program (`subprocess` running PyQt) to get around this.
- Long background work (research, drafting) belongs to the task engine (`System/Tasks`, agents in
  `Agents/*.md`), not to a plugin.

## 4. Adding a tool or plugin

- Copy `Plugins/_Template.py`, rename it (no leading underscore), and fill in `PLUGIN` and
  `run(parameters, player=None, session_memory=None) -> str`. It is found automatically on the next start.
- `run()` returns a **short sentence**, which is spoken. It **never raises**: catch errors and return a
  plain sentence saying what went wrong.
- Any model call goes through **`Brain.Gemini`** (`Gemini.text`, `Gemini.AsJson`, `Gemini.call`). Never
  create your own `genai.Client`: you'd lose the timeouts, the fallback models and the user's chosen provider.
- Anything that changes things outside Orion (sends, deletes, buys, posts) asks first through `Brain/Confirm`,
  and can be undone through `Brain/Undo` where possible.
- Respect **private mode** (`Brain/Privacy.py`): personal data the user marked private doesn't go to Gemini.

## 5. Style

- **PascalCase** for files, folders, functions and methods (`WeatherReport.py`, `CreateDesktopShortcut`).
  Names that Python, Qt or other libraries define keep their own spelling (`run`, `paintEvent`, `__init__`).
- **Plain words** in the UI and in what Orion says.
- **Both themes.** Anything you draw must look right in light and dark mode. Use the colours in
  `Interface/Accents.py`, never fixed ones.
- Keep memory use low. The owner's laptop is the target, and the reactor was cut from 462 MB to 109 MB
  (numpy is limited to one thread). Don't import heavy libraries at start-up; use `System/LazyImport.py`.

## 6. Features that were removed on purpose: never bring them back

- The **wake word**. Orion is always listening unless muted; "Hold to speak" is the only alternative.
- The **Jobs** plugin.

## 7. Things shared with Ryu

- Protocols, the private-mode switches, memory sync and "Orion ⇄ Ryu talk" are shared with the phone through
  the laptop link. A change to a message format must change **both sides** (`../Ryu`, `../pc-link`). Say so
  when you change one side, and don't edit the other project unless asked.
- Ryu has its own rules in `../Ryu/AGENTS.md`.

## 8. Traps that have already bitten

- **Git Bash heredocs mangle backslashes and newlines.** Write code with your file-editing tool or a small
  Python script, not `cat <<EOF`.
- Orion prints emoji. Set the console to UTF-8 (as `Main.py` and `Tests.RunAll` do) or Windows crashes
  on printing.
- Self-repair and Skill Forge write into the project at run time (`Config/Forge/`, backups). Don't delete
  those folders, and don't treat their files as yours to clean up.
