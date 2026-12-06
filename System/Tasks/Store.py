"""
Tasks on disk, one JSON file each, written atomically (port of Mark LVII's core/tasks/store.py).

A task is a small `<id>.json` holding what the task is and where it has got to (the part that is listed
and shown), and one or more `<id>[.<key>].turns.json` files holding model conversations: its checkpoints,
read only by the worker. Keeping them apart means listing tasks never parses a conversation full of web
pages. A research task keeps one conversation per sub-question, hence the key.

Written through a temporary file and a rename, so a crash or a power cut mid-write leaves the previous
version rather than half of a new one.
"""
from __future__ import annotations

import json
import os
import secrets
import shutil
import threading
import time
from pathlib import Path

MAX_EVENTS = 200
KEEP_FINISHED = 100


def NewId() -> str:
    return f"t{time.strftime('%m%d')}{secrets.token_hex(3)}"


def WriteJson(path: Path, data) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    # A virus scanner or an indexer can hold the target for a moment on Windows;
    # one of those should cost a retry, not a lost checkpoint.
    for attempt in range(5):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(0.05 * (attempt + 1))


def ReadJson(path: Path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return default


def _Copy(data):
    return json.loads(json.dumps(data))


class TaskStore:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._tasks: dict[str, dict] = {}
        for path in self.root.glob("*.json"):
            if path.name.endswith(".turns.json"):
                continue
            data = ReadJson(path, None)
            if isinstance(data, dict) and data.get("id"):
                self._tasks[data["id"]] = data

    # ── tasks ────────────────────────────────────────────────────────────────
    def _Path(self, tid: str) -> Path:
        return self.root / f"{tid}.json"

    def Workdir(self, tid: str) -> Path:
        return self.root / tid

    def Create(self, task: dict) -> dict:
        with self._lock:
            self._tasks[task["id"]] = task
            WriteJson(self._Path(task["id"]), task)
            self._Prune()
            return _Copy(task)

    def Get(self, tid: str) -> dict | None:
        with self._lock:
            t = self._tasks.get(str(tid or ""))
            return _Copy(t) if t else None

    def Mutate(self, tid: str, fn) -> dict | None:
        """Change a task under the lock and write it. `fn(task)` edits in place."""
        with self._lock:
            t = self._tasks.get(tid)
            if t is None:
                return None
            fn(t)
            if len(t.get("events") or []) > MAX_EVENTS:
                t["events"] = t["events"][-MAX_EVENTS:]
            WriteJson(self._Path(tid), t)
            return _Copy(t)

    def Update(self, tid: str, **fields) -> dict | None:
        return self.Mutate(tid, lambda t: t.update(fields))

    def All(self) -> list[dict]:
        with self._lock:
            return sorted((_Copy(t) for t in self._tasks.values()), key=lambda t: t.get("created", 0))

    # ── checkpoints ──────────────────────────────────────────────────────────
    def _TurnsPath(self, tid: str, key: str = "") -> Path:
        return self.root / (f"{tid}.{key}.turns.json" if key else f"{tid}.turns.json")

    def LoadTurns(self, tid: str, key: str = "") -> list:
        data = ReadJson(self._TurnsPath(tid, key), [])
        return data if isinstance(data, list) else []

    def SaveTurns(self, tid: str, turns: list, key: str = "") -> None:
        WriteJson(self._TurnsPath(tid, key), turns)

    # ── housekeeping ─────────────────────────────────────────────────────────
    def _Prune(self) -> None:
        """Keep the newest finished tasks; their reports live on regardless."""
        finished = sorted((t for t in self._tasks.values()
                           if t.get("status") in ("done", "failed", "cancelled")),
                          key=lambda t: t.get("created", 0))
        for t in finished[:-KEEP_FINISHED]:
            tid = t["id"]
            self._tasks.pop(tid, None)
            for p in [self._Path(tid)] + list(self.root.glob(f"{tid}.*turns.json")):
                try:
                    p.unlink()
                except OSError:
                    pass
            shutil.rmtree(self.Workdir(tid), ignore_errors=True)
