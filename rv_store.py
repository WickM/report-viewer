"""Storage for comments, report metadata and revisions.

One server process owns the data directory, so a process-wide lock plus atomic
file replacement is enough. Plain JSON keeps working on network filesystems
where SQLite locking does not.
"""

import difflib
import json
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

STATUSES = ("open", "in_progress", "needs_input", "done")
KINDS = ("change", "question")
MAX_TEXT = 10_000
MAX_WAITING = 100  # open long-poll requests; each one holds a server thread
AGENT_GRACE = 8  # seconds an agent still counts as waiting between two polls


def atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_json(path: Path, default):
    """Read JSON. A damaged file is set aside, never silently overwritten."""
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except ValueError:
        os.replace(path, path.with_name(f"{path.name}.corrupt-{int(time.time())}"))
        return default


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _text(value, limit=MAX_TEXT) -> str:
    return value.strip()[:limit] if isinstance(value, str) else ""


class TooManyWaiting(Exception):
    """All long-poll slots are taken."""


class Store:
    def __init__(self, comments_dir: Path, revisions_dir: Path, keep_revisions: int = 20):
        self.comments_dir = comments_dir
        self.revisions_dir = revisions_dir
        self.keep = max(1, keep_revisions)  # the current source is needed for editing
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self._boot = f"{int(time.time() * 1000):x}"
        self._versions = {}
        self._waiting = {}
        self._last_poll = {}
        self._open = 0
        for d in (comments_dir, revisions_dir):
            d.mkdir(parents=True, exist_ok=True)
        # Ids and cursors share one strictly increasing millisecond counter.
        self._last_seq = max(
            (max(c["id"], c["user_seq"]) for c in self.all_comments()), default=0)

    def next_seq(self) -> int:
        with self.lock:
            self._last_seq = max(int(time.time() * 1000), self._last_seq + 1)
            return self._last_seq

    def notify(self, filename: str) -> None:
        with self.changed:
            self._versions[filename] = self._versions.get(filename, 0) + 1
            self.changed.notify_all()

    # -- comments -----------------------------------------------------------

    def _path(self, filename: str) -> Path:
        return self.comments_dir / (filename.replace("/", "_").replace("..", "_") + ".json")

    @staticmethod
    def _upgrade(c: dict) -> dict:
        """Fill in fields that comments from before 1.8 do not have."""
        c.setdefault("status", "done" if c.get("resolved") else "open")
        c.setdefault("kind", "change")
        c.setdefault("role", "user")
        c.setdefault("replies", [])
        c.setdefault("user_seq", c["id"])
        return c

    def _load(self, path: Path) -> list:
        return [self._upgrade(c) for c in read_json(path, [])]

    def comments(self, filename: str) -> list:
        with self.lock:
            return self._load(self._path(filename))

    def all_comments(self) -> list:
        with self.lock:
            return [c for p in sorted(self.comments_dir.glob("*.json")) for c in self._load(p)]

    def _save(self, path: Path, comments: list) -> None:
        atomic_write(path, json.dumps(comments, ensure_ascii=False))

    def add(self, filename: str, items: list, author: str, role: str = "user", status=None) -> list:
        """Append comments in one write, so waiting agents see the whole batch."""
        new = []
        with self.lock:
            path = self._path(filename)
            comments = self._load(path)
            for item in items:
                seq = self.next_seq()
                entry = {
                    "id": seq, "filename": filename,
                    "author": _text(author, 60) or ("Agent" if role == "agent" else "Anonymous"),
                    "role": role, "text": _text(item.get("text")),
                    "quote": _text(item.get("quote")),
                    "kind": item.get("kind") if item.get("kind") in KINDS else "change",
                    "status": "open", "replies": [], "created": _now(),
                    "user_seq": seq if role == "user" else 0,
                }
                for key, limit in (("prefix", 200), ("suffix", 200), ("element", 500),
                                   ("element_label", 200), ("excal_id", 200)):
                    # prefix/suffix keep their outer spaces: they are match context
                    if isinstance(item.get(key), str) and item[key]:
                        entry[key] = item[key][:limit]
                for key in ("pos", "revision", "card_ref"):
                    if isinstance(item.get(key), int) and not isinstance(item[key], bool):
                        entry[key] = item[key]
                if status:
                    self._set_status(entry, status)
                comments.append(entry)
                new.append(entry)
            self._save(path, comments)
            self.notify(filename)
        return new

    def _edit(self, cid: int, change):
        """Run change(comment, list) on one comment and save. None if unknown."""
        with self.lock:
            for path in self.comments_dir.glob("*.json"):
                comments = self._load(path)
                for c in comments:
                    if c["id"] == cid:
                        change(c, comments)
                        self._save(path, comments)
                        self.notify(c["filename"])
                        return c
        return None

    def _set_status(self, c: dict, status: str) -> None:
        c["status"] = status
        c["resolved"] = status == "done"
        if status == "done":
            c["resolvedAt"] = _now()
        else:
            c.pop("resolvedAt", None)

    def update(self, cid: int, role: str, status=None, text=None, kind=None):
        def change(c, _):
            if text:
                c["text"] = _text(text)
                c["edited"] = _now()
            if kind:
                c["kind"] = kind
            if status:
                self._set_status(c, status)
            if role == "user":
                c["user_seq"] = self.next_seq()
        return self._edit(cid, change)

    def reply(self, cid: int, author: str, text: str, role: str, status=None):
        def change(c, _):
            seq = self.next_seq()
            c["replies"].append({
                "id": seq, "role": role, "text": _text(text), "created": _now(),
                "author": _text(author, 60) or ("Agent" if role == "agent" else "Anonymous"),
            })
            if role == "user":
                c["user_seq"] = seq
                self._set_status(c, "open")
            elif status:
                self._set_status(c, status)
        return self._edit(cid, change)

    def delete(self, cid: int) -> bool:
        return self._edit(cid, lambda c, all_: all_.remove(c)) is not None

    def resolve_many(self, filename: str, ids) -> list:
        """Mark comments of one report as done; returns the ids that existed."""
        with self.lock:
            path = self._path(filename)
            comments = self._load(path)
            hit = [c for c in comments if c["id"] in ids]
            for c in hit:
                self._set_status(c, "done")
            if hit:
                self._save(path, comments)
                self.notify(filename)
            return [c["id"] for c in hit]

    def drop(self, filename: str) -> None:
        with self.lock:
            self._path(filename).unlink(missing_ok=True)
            shutil.rmtree(self._rev_dir(filename), ignore_errors=True)
            self.notify(filename)

    # -- waiting ------------------------------------------------------------

    def agent_waiting(self, filename: str) -> bool:
        return (self._waiting.get(filename, 0) > 0
                or time.monotonic() - self._last_poll.get(filename, -1e9) < AGENT_GRACE)

    def _sleep(self, seconds: float) -> None:
        """Wait for a change; caller holds the lock."""
        if self._open >= MAX_WAITING:
            raise TooManyWaiting
        self._open += 1
        try:
            self.changed.wait(seconds)
        finally:
            self._open -= 1

    def wait_feedback(self, filename: str, after: int, wait: float, get_info) -> dict:
        """User activity newer than `after`; blocks up to `wait` seconds."""
        deadline = time.monotonic() + wait
        with self.changed:
            if wait:
                self._waiting[filename] = self._waiting.get(filename, 0) + 1
                self.notify(filename)
            try:
                while True:
                    items = [c for c in self.comments(filename)
                             if c["user_seq"] > after and c["status"] != "done"]
                    info = get_info()
                    ok = info.get("approved")
                    approved = bool(ok and ok["seq"] > after)
                    left = deadline - time.monotonic()
                    if items or approved or left <= 0:
                        break
                    self._sleep(left)
            finally:
                if wait:
                    self._waiting[filename] -= 1
                    if items or approved:
                        self._last_poll.pop(filename, None)  # now working, not waiting
                    else:
                        self._last_poll[filename] = time.monotonic()
                    self.notify(filename)
        cursor = max([after] + [c["user_seq"] for c in items] + ([ok["seq"]] if approved else []))
        return {"filename": filename, "has_feedback": bool(items or approved),
                "approved": approved, "edited": info.get("edited"), "comments": items, "cursor": cursor}

    def _token(self, filename: str) -> str:
        return (f"{self._boot}-{self._versions.get(filename, 0)}"
                f"-{int(self.agent_waiting(filename))}")

    def wait_change(self, filename: str, since: str, wait: float) -> str:
        """Block until the report state differs from `since`; returns the new token."""
        deadline = time.monotonic() + wait
        with self.changed:
            while self._token(filename) == since:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._sleep(min(left, 2))  # presence expires without an event
            return self._token(filename)

    # -- revisions ----------------------------------------------------------

    def _rev_dir(self, filename: str) -> Path:
        return self.revisions_dir / os.path.basename(filename)

    def revisions(self, filename: str) -> list:
        return sorted(int(p.stem) for p in self._rev_dir(filename).glob("*.html")
                      if p.stem.isdigit())

    def save_revision(self, filename: str, number: int, html: str, source=None) -> None:
        d = self._rev_dir(filename)
        d.mkdir(parents=True, exist_ok=True)
        atomic_write(d / f"{number}.html", html)
        if source is not None:
            atomic_write(d / f"{number}.src", source)
        for old in self.revisions(filename)[:-self.keep]:
            for p in d.glob(f"{old}.*"):
                p.unlink()

    def keep_autosave(self, filename: str, number: int, path: Path) -> None:
        d = self._rev_dir(filename)
        d.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, d / f"{number}.autosave.json")
        path.unlink()

    def revision_html(self, filename: str, number: int):
        p = self._rev_dir(filename) / f"{number}.html"
        return p.read_text(encoding="utf-8") if p.exists() else None

    def source(self, filename: str, number: int):
        """Source of a revision; None for versions from before 1.8."""
        p = self._rev_dir(filename) / f"{number}.src"
        return p.read_text(encoding="utf-8") if p.exists() else None

    def revision_source(self, filename: str, number: int):
        source = self.source(filename, number)
        return self.revision_html(filename, number) if source is None else source


def _words(old: str, new: str) -> tuple:
    """Word-level parts of a changed line: [[changed, text], ...] per side."""
    if len(old) + len(new) > 8000:
        return [[True, old]], [[True, new]]
    a, b = _split(old), _split(new)
    left, right = [], []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if i2 > i1:
            left.append([op != "equal", "".join(a[i1:i2])])
        if j2 > j1:
            right.append([op != "equal", "".join(b[j1:j2])])
    return left, right


def _split(line: str) -> list:
    out, word = [], ""
    for ch in line:
        if ch.isalnum():
            word += ch
        else:
            if word:
                out.append(word)
                word = ""
            out.append(ch)
    return out + [word] if word else out


def diff_lines(old: str, new: str, context: int = 2) -> list:
    """Rows [kind, parts] with kind in ' ', '-', '+', '…'."""
    a, b = old.splitlines(), new.splitlines()
    rows = []
    for n, group in enumerate(difflib.SequenceMatcher(None, a, b).get_grouped_opcodes(context)):
        if n:
            rows.append(["…", []])
        for op, i1, i2, j1, j2 in group:
            if op == "equal":
                rows += [[" ", [[False, line]]] for line in a[i1:i2]]
                continue
            pairs = ([_words(x, y) for x, y in zip(a[i1:i2], b[j1:j2])]
                     if i2 - i1 == j2 - j1 else None)
            rows += [["-", pairs[k][0] if pairs else [[True, line]]]
                     for k, line in enumerate(a[i1:i2])]
            rows += [["+", pairs[k][1] if pairs else [[True, line]]]
                     for k, line in enumerate(b[j1:j2])]
    return rows
