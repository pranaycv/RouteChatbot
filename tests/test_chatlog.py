# Written for this project with AI assistance; no code copied from other sources.
"""Chat records: masked, kept 30 days, and joined with the copy on GitHub so a restart loses nothing."""

from __future__ import annotations

import base64
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

from routechat import chatlog
from routechat.stubs import RUNNING_UTTERANCE

_APP = Path(__file__).resolve().parents[1] / "routechat" / "app.py"


def _rows(path: Path) -> list[dict]:
    with closing(sqlite3.connect(path)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute("SELECT * FROM turns ORDER BY ts, rowid")]


class FakeGitHub:
    """The few Git data calls chatlog makes, kept in memory."""

    def __init__(self):
        self.objects, self.refs, self.posts = {}, {}, []

    def _new(self, kind, value):
        sha = f"{kind}{len(self.objects)}"
        self.objects[sha] = value
        return sha

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"] == "Bearer token-for-test"
        path = request.url.path.split("/repos/team/app", 1)[1]
        body = json.loads(request.content) if request.content else {}
        if request.method == "GET" and path.startswith("/git/ref/heads/"):
            sha = self.refs.get(path.rsplit("/", 1)[1])
            return httpx.Response(404) if sha is None else httpx.Response(200, json={"object": {"sha": sha}})
        if request.method == "GET" and path.startswith("/git/trees/"):
            tree = self.objects[self.objects[path.rsplit("/", 1)[1]]["tree"]]
            return httpx.Response(200, json={"tree": tree})
        if request.method == "GET" and path.startswith("/git/blobs/"):
            return httpx.Response(200, json={"content": self.objects[path.rsplit("/", 1)[1]]})
        self.posts.append((request.method, path, body))
        if path == "/git/blobs":
            return httpx.Response(201, json={"sha": self._new("blob", body["content"])})
        if path == "/git/trees":
            return httpx.Response(201, json={"sha": self._new("tree", body["tree"])})
        if path == "/git/commits":
            assert body["parents"] == [] and "[skip ci]" in body["message"]
            return httpx.Response(201, json={"sha": self._new("commit", body)})
        if path == "/git/refs":
            self.refs[body["ref"].rsplit("/", 1)[1]] = body["sha"]
            return httpx.Response(201, json={})
        if request.method == "PATCH":
            assert body["force"] is True
            self.refs[path.rsplit("/", 1)[1]] = body["sha"]
            return httpx.Response(200, json={})
        raise AssertionError(f"unexpected call {request.method} {path}")

    def file(self, branch="chatlog") -> bytes:
        tree = self.objects[self.objects[self.refs[branch]]["tree"]]
        blob = next(item["sha"] for item in tree if item["path"] == chatlog.FILE_NAME)
        return base64.b64decode(self.objects[blob])


@pytest.fixture
def github(monkeypatch):
    fake = FakeGitHub()
    monkeypatch.setenv("ROUTECHAT_CHATLOG_TOKEN", "token-for-test")
    monkeypatch.setenv("ROUTECHAT_CHATLOG_REPO", "team/app")
    monkeypatch.setattr(chatlog, "_start_sync", lambda: None)
    return fake, httpx.Client(transport=httpx.MockTransport(fake))


def test_a_turn_is_stored_masked_and_without_github_stays_on_this_server(tmp_path):
    chatlog.record({"message": "Bike from 25 King St W, mail ada@example.com", "reply": "Here's a route", "mode": "sample"})
    [row] = _rows(tmp_path / "chatlog.db")
    assert row["message"] == "Bike from [ADDRESS] W, mail [EMAIL]"
    assert row["reply"] == "Here's a route" and row["mode"] == "sample" and row["id"] and row["ts"]
    assert not chatlog.shared()


def test_saves_join_with_github_so_a_restart_loses_nothing(tmp_path, monkeypatch, github):
    fake, http = github
    chatlog.record({"id": "a", "message": "first"})
    assert chatlog.sync(http) == 1
    # A restart: Streamlit Cloud starts with no local file.
    (tmp_path / "chatlog.db").unlink()
    chatlog.record({"id": "b", "message": "second"})
    assert chatlog.sync(http) == 2
    saved = tmp_path / "saved.db"
    saved.write_bytes(fake.file())
    assert [row["message"] for row in _rows(saved)] == ["first", "second"]
    commits = [post for post in fake.posts if post[1] == "/git/commits"]
    assert len(commits) == 2 and all(post[2]["parents"] == [] for post in commits)


def test_records_older_than_30_days_are_removed(tmp_path, github):
    _, http = github
    old = (datetime.now(timezone.utc) - timedelta(days=31)).isoformat(timespec="milliseconds")
    chatlog.record({"id": "old", "ts": old, "message": "old"})
    chatlog.record({"id": "new", "message": "new"})
    assert chatlog.sync(http) == 1
    assert [row["id"] for row in _rows(tmp_path / "chatlog.db")] == ["new"]


def test_a_save_that_raced_another_reads_again(tmp_path, monkeypatch, github):
    fake, http = github
    chatlog.record({"id": "a", "message": "mine"})
    real_head, calls = chatlog._GitHub.head, []

    def head(self):
        calls.append(1)
        # The second look, just before the branch moves, sees a save from elsewhere once.
        return "someone-else" if len(calls) == 2 else real_head(self)

    monkeypatch.setattr(chatlog._GitHub, "head", head)
    assert chatlog.sync(http) == 1
    assert len(calls) == 4


def test_no_save_without_a_repository(monkeypatch):
    monkeypatch.setenv("ROUTECHAT_CHATLOG_TOKEN", "token-for-test")
    assert chatlog.sync() == 0 and not chatlog.shared()


def test_pull_needs_a_token(monkeypatch):
    with pytest.raises(SystemExit):
        chatlog.pull()


def test_the_app_records_each_turn_and_tells_visitors(tmp_path, monkeypatch):
    monkeypatch.setenv("STUBS", "1")
    monkeypatch.setenv("ROUTECHAT_CHATLOG_TOKEN", "token-for-test")
    monkeypatch.setenv("ROUTECHAT_CHATLOG_REPO", "team/app")
    started = []
    monkeypatch.setattr(chatlog, "_start_sync", lambda: started.append(1))
    app = AppTest.from_file(str(_APP), default_timeout=30)
    app.run()
    assert any("are saved, with personal details hidden" in block.value for block in app.markdown)
    app.chat_input[0].set_value(RUNNING_UTTERANCE).run()
    app.chat_input[0].set_value("call me on 416-555-0199").run()
    assert not app.exception
    rows = _rows(tmp_path / "chatlog.db")
    assert [row["message"] for row in rows][0] == RUNNING_UTTERANCE
    assert "[PHONE]" in rows[1]["message"]
    assert rows[0]["reply"].startswith("Here's a 4.2 km bike route")
    assert rows[0]["mode"] == "sample" and rows[0]["distance_m"] and rows[0]["visit"] == rows[1]["visit"]
    assert started == [1, 1]


def test_no_notice_when_records_stay_on_the_server(monkeypatch):
    monkeypatch.setenv("STUBS", "1")
    app = AppTest.from_file(str(_APP), default_timeout=30)
    app.run()
    assert not any("are saved" in block.value for block in app.markdown)
