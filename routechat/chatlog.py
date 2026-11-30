# Written for this project with AI assistance; no code copied from other sources.
"""A record of every question asked in the app and every reply it gave.

The records are kept in one SQLite file, so they can be read with any SQLite tool.
Each server writes its own copy (data/chatlog.db, or ROUTECHAT_CHATLOG). When
ROUTECHAT_CHATLOG_TOKEN is set, that copy is also kept on GitHub:

- in the repository ROUTECHAT_CHATLOG_REPO, on the branch ROUTECHAT_CHATLOG_BRANCH
  (default "chatlog"), as chatlog.db;
- that branch has no code and only one commit. Each save replaces it, so a record
  that is removed is gone from the branch, and a save never redeploys the app or runs CI;
- before each save the copy on GitHub is read and the two are joined, so a restart of
  the app (Streamlit Cloud does not keep files) never loses what was saved before.

Policy P-06: every text is masked with mask_for_log before it is stored, and records
older than 30 days are removed at each save. Keys are never part of a record.

Read the records on a laptop:  uv run python -m routechat.chatlog pull
"""

from __future__ import annotations

import base64
import os
import sqlite3
import sys
import tempfile
import threading
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from routechat.config import ROOT
from routechat.logging import RETENTION_DAYS, mask_for_log

FILE_NAME = "chatlog.db"
_COLUMNS = (
    "id", "ts", "visit", "request_id", "mode", "message", "refined", "reply",
    "action", "decision", "handoff_reason", "travel_mode", "distance_m", "duration_s", "seconds",
)
_TEXT = ("message", "refined", "reply")
_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS turns (
    {_COLUMNS[0]} TEXT PRIMARY KEY,
    {", ".join(f"{name} {'REAL' if name in ('distance_m', 'duration_s', 'seconds') else 'TEXT'}" for name in _COLUMNS[1:])}
)
"""
_README = """# RouteChat chat records

This branch holds no code. `chatlog.db` is a SQLite file with one row per question asked in the
live app: the masked question, the masked refined question, the masked reply, and what the app
decided. Rows older than 30 days are removed (policy P-06). The app replaces this branch on every
save, so it always has one commit.

Read it on a laptop: `uv run python -m routechat.chatlog pull`, then open `data/chatlog.db`.
"""

_lock = threading.Lock()
_dirty = threading.Event()
_worker: threading.Thread | None = None


def local_path() -> Path:
    override = os.environ.get("ROUTECHAT_CHATLOG")
    return Path(override) if override else ROOT / "data" / FILE_NAME


def _remote() -> tuple[str, str, str] | None:
    """(token, repository, branch), or None when the records stay on this server."""
    token = os.environ.get("ROUTECHAT_CHATLOG_TOKEN", "").strip()
    repo = os.environ.get("ROUTECHAT_CHATLOG_REPO", "").strip()
    if not token or not repo:
        return None
    return token, repo, os.environ.get("ROUTECHAT_CHATLOG_BRANCH", "").strip() or "chatlog"


def shared() -> bool:
    """True when the records leave this server, so visitors are told."""
    return _remote() is not None


def _open(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    db.execute(_SCHEMA)
    return db


def record(entry: dict[str, Any]) -> None:
    """Store one turn, then save to GitHub in the background. A failure never reaches the user."""
    row = {name: entry.get(name) for name in _COLUMNS}
    row["id"] = row["id"] or uuid4().hex
    row["ts"] = row["ts"] or datetime.now(timezone.utc).isoformat(timespec="milliseconds")
    for name in _TEXT:
        if row[name] is not None:
            row[name] = mask_for_log(str(row[name]))
    try:
        with _lock, closing(_open(local_path())) as db, db:
            db.execute(f"INSERT OR IGNORE INTO turns VALUES ({', '.join('?' * len(_COLUMNS))})", [row[n] for n in _COLUMNS])
    except sqlite3.Error:
        return
    if _remote() is not None:
        _start_sync()


def _start_sync() -> None:
    """One worker saves. A turn that comes while it works makes it save once more."""
    global _worker
    _dirty.set()
    with _lock:
        if _worker is not None and _worker.is_alive():
            return
        _worker = threading.Thread(target=_sync_loop, name="chatlog-sync", daemon=True)
        _worker.start()


def _sync_loop() -> None:
    while _dirty.is_set():
        _dirty.clear()
        try:
            sync()
        except (httpx.HTTPError, sqlite3.Error, ValueError, KeyError):
            # The rows stay in the local file, and the next turn tries again.
            return


class _GitHub:
    def __init__(self, token: str, repo: str, branch: str, http: httpx.Client | None = None):
        self.repo, self.branch = repo, branch
        self.http = http or httpx.Client(timeout=30)
        self.headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"}

    def _call(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        reply = self.http.request(method, f"https://api.github.com/repos/{self.repo}{path}", headers=self.headers, **kwargs)
        if reply.status_code != 404:
            reply.raise_for_status()
        return reply

    def head(self) -> str | None:
        reply = self._call("GET", f"/git/ref/heads/{self.branch}")
        return None if reply.status_code == 404 else reply.json()["object"]["sha"]

    def download(self, head: str) -> bytes | None:
        tree = self._call("GET", f"/git/trees/{head}").json()["tree"]
        blob = next((item["sha"] for item in tree if item["path"] == FILE_NAME), None)
        if blob is None:
            return None
        return base64.b64decode(self._call("GET", f"/git/blobs/{blob}").json()["content"])

    def replace(self, data: bytes, rows: int, head: str | None) -> None:
        def blob(content: bytes) -> str:
            body = {"content": base64.b64encode(content).decode(), "encoding": "base64"}
            return self._call("POST", "/git/blobs", json=body).json()["sha"]

        tree = self._call("POST", "/git/trees", json={"tree": [
            {"path": FILE_NAME, "mode": "100644", "type": "blob", "sha": blob(data)},
            {"path": "README.md", "mode": "100644", "type": "blob", "sha": blob(_README.encode())},
        ]}).json()["sha"]
        message = f"Chat records: {rows} rows [skip ci]"
        commit = self._call("POST", "/git/commits", json={"message": message, "tree": tree, "parents": []}).json()["sha"]
        if self.head() != head:
            # Someone saved after this read. Their rows would be lost, so read and join again.
            raise ValueError("chatlog branch moved")
        if head is None:
            self._call("POST", "/git/refs", json={"ref": f"refs/heads/{self.branch}", "sha": commit})
        else:
            self._call("PATCH", f"/git/refs/heads/{self.branch}", json={"sha": commit, "force": True})


def _join(local: Path, remote: bytes | None) -> int:
    """Add the GitHub rows to the local file, drop rows past the 30 days, and return the count."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat(timespec="milliseconds")
    with closing(_open(local)) as db, db:
        if remote:
            with tempfile.TemporaryDirectory() as folder:
                other = Path(folder) / FILE_NAME
                other.write_bytes(remote)
                with closing(_open(other)):
                    pass
                db.execute("ATTACH DATABASE ? AS remote", (str(other),))
                db.execute("INSERT OR IGNORE INTO turns SELECT * FROM remote.turns")
                db.commit()
                db.execute("DETACH DATABASE remote")
        db.execute("DELETE FROM turns WHERE ts < ?", (cutoff,))
        return db.execute("SELECT COUNT(*) FROM turns").fetchone()[0]


def sync(http: httpx.Client | None = None, attempts: int = 3) -> int:
    """Join this server's rows with the ones on GitHub and save the result there. Returns the row count."""
    remote = _remote()
    if remote is None:
        return 0
    github = _GitHub(*remote, http=http)
    for attempt in range(attempts):
        head = github.head()
        with _lock:
            rows = _join(local_path(), github.download(head) if head else None)
            data = local_path().read_bytes()
        try:
            github.replace(data, rows, head)
            return rows
        except ValueError:
            if attempt + 1 == attempts:
                raise
    return rows


def pull(http: httpx.Client | None = None) -> int:
    """Copy the GitHub records into the local file, for reading. Returns the row count."""
    remote = _remote()
    if remote is None:
        raise SystemExit("Set ROUTECHAT_CHATLOG_TOKEN and ROUTECHAT_CHATLOG_REPO first (a read-only token is enough).")
    github = _GitHub(*remote, http=http)
    head = github.head()
    with _lock:
        return _join(local_path(), github.download(head) if head else None)


if __name__ == "__main__":
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
    if sys.argv[1:] != ["pull"]:
        raise SystemExit("usage: python -m routechat.chatlog pull")
    print(f"{pull()} rows in {local_path()}")
