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


def _trip(mode="bike", end="University of Toronto", line=None):
    """A finished turn like the sample ride, with its mode, end and line changed."""
    from routechat import stubs

    places = stubs.running_places()
    places[-1] = places[-1].model_copy(update={"name": end})
    final = stubs.running_final()
    if line is not None:
        final = final.model_copy(update={"route_geojson": stubs.LineString(coordinates=line)})
    return {
        "final": final,
        "places": places,
        "candidates": [stubs.running_candidate().model_copy(update={"mode": mode})],
        "report": stubs.running_report(),
    }


def test_file_name_says_which_route_it_is():
    from routechat import app as ui

    name = ui._file_name(_trip(end="University of Toronto, 27 King's College Cir"), 2)
    assert name == "routechat-route-2-cycling-king-station-to-university-of-toronto-via-canadian-tire-yonge-4.2km.gpx"


def test_earlier_route_can_be_shown_and_exported(tmp_path, monkeypatch):
    monkeypatch.setenv("STUBS", "1")
    monkeypatch.setenv("ROUTECHAT_LOG", str(tmp_path / "events.jsonl"))
    monkeypatch.setenv("ROUTECHAT_HANDOFF_QUEUE", str(tmp_path / "handoff.jsonl"))
    app = AppTest.from_file(str(_APP), default_timeout=30)
    app.run()
    first = _trip()
    second = _trip(mode="walk", end="Union Station", line=[[-79.3778, 43.6490], [-79.3806, 43.6453]])
    app.session_state["routes"] = [first, second]
    app.session_state["route_shown"] = 1
    app.session_state["last"] = second
    app.run()
    picker = app.selectbox(key="route_pick-0")
    assert picker.options[0].startswith("Route 2 · Walking · King Station to Union Station")
    assert picker.options[1].startswith("Route 1 · Cycling · King Station to University of Toronto")
    assert "Walking" in " ".join(block.value for block in app.markdown)
    picker.set_value(0).run()
    assert app.session_state["route_shown"] == 0
    assert "Cycling" in " ".join(block.value for block in app.markdown)
    assert len(app.get("download_button")) == 1


def test_same_route_again_is_not_saved_twice(tmp_path, monkeypatch):
    monkeypatch.setenv("STUBS", "1")
    monkeypatch.setenv("ROUTECHAT_LOG", str(tmp_path / "events.jsonl"))
    monkeypatch.setenv("ROUTECHAT_HANDOFF_QUEUE", str(tmp_path / "handoff.jsonl"))
    app = AppTest.from_file(str(_APP), default_timeout=30)
    app.run()
    app.chat_input[0].set_value(RUNNING_UTTERANCE).run()
    app.chat_input[0].set_value(RUNNING_UTTERANCE).run()
    assert len(app.session_state["routes"]) == 1
    assert not app.selectbox
