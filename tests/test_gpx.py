# Written for this project with AI assistance; no code copied from other sources.
"""The GPX file holds the exact route line and the trip's places."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from routechat.gpx import build_gpx
from routechat.stubs import RUNNING_UTTERANCE

_NS = {"g": "http://www.topografix.com/GPX/1/1"}
_APP = Path(__file__).resolve().parents[1] / "routechat" / "app.py"


def test_track_keeps_every_point_and_height():
    line = [[-79.38, 43.65, 90.0], [-79.381, 43.651, 92.5], [-79.382, 43.652]]
    places = [("origin", "Union Station", -79.38, 43.65), ("destination", "Tim's & Co <Queen>", -79.382, 43.652)]
    root = ET.fromstring(build_gpx(line, places, "RouteChat running route"))
    points = root.findall(".//g:trkpt", _NS)
    assert [(float(p.get("lon")), float(p.get("lat"))) for p in points] == [(x[0], x[1]) for x in line]
    assert [p.findtext("g:ele", namespaces=_NS) for p in points] == ["90.0", "92.5", None]
    names = [w.findtext("g:name", namespaces=_NS) for w in root.findall("g:wpt", _NS)]
    assert names == ["Start: Union Station", "End: Tim's & Co <Queen>"]


def test_one_point_is_not_a_route():
    with pytest.raises(ValueError):
        build_gpx([[-79.38, 43.65]])


def test_app_offers_the_gpx_download(tmp_path, monkeypatch):
    monkeypatch.setenv("STUBS", "1")
    monkeypatch.setenv("ROUTECHAT_LOG", str(tmp_path / "events.jsonl"))
    monkeypatch.setenv("ROUTECHAT_HANDOFF_QUEUE", str(tmp_path / "handoff.jsonl"))
    app = AppTest.from_file(str(_APP), default_timeout=30)
    app.run()
    assert not app.get("download_button")
    app.chat_input[0].set_value(RUNNING_UTTERANCE).run()
    buttons = app.get("download_button")
    assert len(buttons) == 1
    assert buttons[0].proto.label == "Download route (GPX)"
