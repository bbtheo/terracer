"""Tests for the Terracer app's pure data layer and page shell.

The app module is imported BY FILE PATH (no assumed package import path) so the
tests run regardless of how `src/app` is laid out on sys.path.
"""

from __future__ import annotations

import importlib.util
import json
import re
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

REPO = Path(__file__).resolve().parents[1]
APP_PATH = REPO / "src" / "app" / "app.py"
DATA_PATH = REPO / "src" / "app" / "data.py"
WWW = REPO / "src" / "app" / "www"


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _data():
    return _load("terracer_data", DATA_PATH)


def _payload():
    return _data().build_payload()


def _map():
    D = _data()
    geometry = D.build_map()
    return {
        "bounds": geometry["bounds"],
        "blocks": [(values[0], rings[0]) for values, rings in D.decode_layer(geometry["blocks"], 1)],
        "roads": [(values[0], rings[0]) for values, rings in D.decode_layer(geometry["roads"], 1)],
        "rails": [rings[0] for _, rings in D.decode_layer(geometry["rails"], 0)],
        "water": [rings for _, rings in D.decode_layer(geometry["water"], 0, rings_per_feature=True)],
    }


def test_loaders_return_expected_shapes():
    D = _data()
    terraces = D.load_terraces()
    assert len(terraces) >= 43
    assert {"id", "name", "week_hours", "hours_known"}.issubset(terraces.columns)
    for week in terraces["week_hours"]:
        assert set(week.keys()) == set(range(7))

    shadows = D.load_shadows()
    assert len(shadows) > 30000
    assert str(shadows["datetime"].dt.tz) == "Europe/Helsinki"

    blocks = D.load_blocks()
    assert len(blocks) > 1000
    assert (blocks["height"] >= 3).all()


def test_half_hour_grid():
    D = _data()
    assert len(D.SLOT_MINUTES) == 31
    assert D.SLOT_MINUTES[0] == 8 * 60 and D.SLOT_MINUTES[-1] == 23 * 60


def test_week_hours_parsing():
    D = _data()
    week = D._parse_week_hours('{"Mon":[900,1380],"Tue":null}')
    assert week[0] == (900, 1380) and week[1] is None and week[6] is None
    assert D._parse_week_hours("not json") == {i: None for i in range(7)}


def test_hours_known_only_when_given():
    D = _data()
    closed_all_week = json.dumps({day: None for day in D._WEEKDAYS})
    assert D._hours_known('{"Mon":[900,1380]}')
    assert D._hours_known(closed_all_week)  # known: closed every day
    for missing in (None, "", "  ", "{}", "not json", float("nan")):
        assert not D._hours_known(missing)


def test_effective_close_handles_past_midnight():
    D = _data()
    assert D._effective_close(16 * 60, 2 * 60) == 24 * 60
    assert D._effective_close(16 * 60, None) == 24 * 60
    assert D._effective_close(16 * 60, 22 * 60) == 22 * 60


def test_peak_sun_tracks_the_season():
    D = _data()
    summer, summer_time = D.peak_sun(date(2026, 6, 18))
    winter, _ = D.peak_sun(date(2026, 12, 17))
    assert 50 < summer < 56 and 4 < winter < 9
    assert 12 * 60 < summer_time < 15 * 60


def test_fraction_encoding_keeps_the_sunny_threshold():
    D = _data()
    assert D._encode_fractions([0.0, 0.49, 0.5, 1.0]) == "045a"


def test_payload_shape():
    payload = _payload()
    assert len(payload["slots"]) == 31
    assert len(payload["bars"]) >= 43
    assert len({b["id"] for b in payload["bars"]}) == len(payload["bars"])
    assert len(payload["dates"]) == 27
    assert len(payload["origin"]) == 2 and len(payload["centre"]) == 2
    for bar in payload["bars"]:
        assert len(bar["h"]) == 7
        for span in bar["h"]:
            assert span is None or span[0] < span[1]
    for row in payload["dates"]:
        assert len(row["sun"]) == 31
        assert len(row["s"]) == len(payload["bars"])  # in the order of the bars
        assert all(len(digits) == 31 for digits in row["s"])


def test_default_centre_is_kallio():
    payload = _payload()
    x, y = payload["centre"]
    x0, y0, x1, y1 = payload["bounds"]
    assert x0 < x < x1 and y0 < y < y1
    # The Kallio cluster's own centre, within a few hundred metres.
    bars = payload["bars"]
    kallio = [b for b in bars if abs(b["x"] - x) < 900 and abs(b["y"] - y) < 900]
    assert len(kallio) >= 30


def test_map_geometry_is_not_inline():
    payload = _payload()
    assert not {"blocks", "roads", "rails", "water"} & set(payload)
    geometry = json.loads(_data().map_json())
    assert set(geometry) == {"blocks", "roads", "rails", "water", "north"}
    assert all(isinstance(v, int) for v in geometry["blocks"][:200])


def test_delta_encoding_round_trips():
    D = _data()
    cursor = [0, 0]
    rings = [[(10, 20), (13, 20), (13, 25)], [(500, -40), (502, -41)]]
    flat = []
    for height, ring in zip((12, 7), rings):
        flat += [height, len(ring), *D._deltas(ring, cursor)]
    assert flat[:8] == [12, 3, 10, 20, 3, 0, 0, 5]
    assert D.decode_layer(flat, 1) == [([12], [rings[0]]), ([7], [rings[1]])]
    water = [2, 3, 0, 0, 4, 0, 0, 4, 1, 1, 1]  # one polygon, two rings, one cursor
    assert D.decode_layer(water, 0, rings_per_feature=True) == [([], [[(0, 0), (4, 0), (4, 4)], [(5, 5)]])]


def test_payload_includes_measured_sunshine():
    sunshine = _payload()["sunshine"]
    assert sunshine["2026-01-01"] and all(len(v) == 31 for v in sunshine.values())


def test_samples_record_their_clock_offset():
    offsets = {row["doy"]: row["utc"] for row in _payload()["dates"]}
    assert offsets[85] == 2  # 26 March, winter time
    assert offsets[99] == 3  # 9 April, summer time
    assert offsets[295] == 3  # 22 October, summer time
    assert offsets[309] == 2  # 5 November, winter time


def test_map_covers_every_bar():
    # The western bars used to fall outside the building data.
    payload, geometry = _payload(), _map()
    x0, y0, x1, y1 = payload["bounds"]
    blocks = geometry["blocks"]
    for bar in payload["bars"]:
        assert x0 <= bar["x"] <= x1 and y0 <= bar["y"] <= y1
        nearby = sum(
            1
            for _, ring in blocks
            if abs(ring[0][0] - bar["x"]) < 150 and abs(ring[0][1] - bar["y"]) < 150
        )
        assert nearby > 0, bar["n"]


def test_dots_sit_on_terraces_not_rooftops():
    from shapely import STRtree, Point
    from shapely.geometry import Polygon

    payload = _payload()
    tree = STRtree([Polygon(ring).buffer(0) for _, ring in _map()["blocks"] if len(ring) >= 3])
    on_roof = sum(len(tree.query(Point(b["x"], b["y"]), predicate="within")) > 0 for b in payload["bars"])
    assert on_roof < len(payload["bars"]) / 4


def test_map_has_streets_and_water():
    geometry = _map()
    x0, y0, x1, y1 = geometry["bounds"]
    margin = 200  # streets and water are clipped to the map area, not to the footprints
    assert {width for width, _ in geometry["roads"]} == {3, 8, 13}
    for _, line in geometry["roads"]:
        assert len(line) >= 2
        assert all(x0 - margin < x < x1 + margin and y0 - margin < y < y1 + margin for x, y in line)
    assert geometry["water"]
    assert all(len(ring) >= 3 for rings in geometry["water"] for ring in rings)


def test_map_has_railway_tracks():
    geometry = _map()
    x0, y0, x1, y1 = geometry["bounds"]
    assert geometry["rails"]
    for line in geometry["rails"]:
        assert len(line) >= 2
        assert all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in line)
    # The main line leaves the map at its north edge, many tracks wide.
    assert sum(max(y for _, y in line) >= y1 - 2 for line in geometry["rails"]) >= 8


def test_payload_json_is_safe_in_a_script_tag():
    D = _data()
    text = D.payload_json()
    assert "</" not in text
    assert len(json.loads(text)["bars"]) == len(_payload()["bars"])


@pytest.fixture(scope="module")
def web(tmp_path_factory):
    """The app module, with a database of its own and no call for recent sunshine."""
    with pytest.MonkeyPatch.context() as patch:
        patch.delenv("SUPABASE_URL", raising=False)
        patch.setenv("TERRACER_DB", str(tmp_path_factory.mktemp("app") / "terracer.sqlite"))
        module = _load("terracer_app", APP_PATH)
        patch.setattr(module.sunshine, "recent_days", lambda history: {})
        yield module


def test_page_says_its_language_and_asks_no_one_else_for_anything(web):
    from starlette.testclient import TestClient

    client = TestClient(web.app)
    page = client.get("/").text
    assert page.count("<html") == 1 and '<html lang="en">' in page
    # The page reloads only after asking for this, so that it never gives way to an error page.
    assert client.head("/").status_code == 200
    head = page[: page.index("<body")]
    assert not re.findall(r'(?:href|src)="(?:https?:)?//[^"]*', head)
    # The font is served from here, and the preload is for the very file the styles name.
    css = (WWW / "terracer.css").read_text(encoding="utf-8")
    assert "//" not in "".join(re.findall(r"url\(([^)]*)\)", css))
    fonts = re.findall(r"url\((nunito-[^)]*)\)", css)
    assert len(fonts) == 3 and web.FONT in fonts and f'href="{web.FONT}"' in head
    for url in fonts:
        assert client.get("/" + url).content[:4] == b"wOF2"


def _ask(web, name, value):
    """Send one message as the page does and return the server's answer to it."""
    from starlette.testclient import TestClient

    with TestClient(web.app).websocket_connect("/websocket/") as socket:
        socket.send_json({"method": "init", "data": {}})
        socket.send_json({"method": "update", "data": {name: value}})
        while True:
            custom = socket.receive_json().get("custom", {})
            if name.replace("_", "-") in custom:
                return custom[name.replace("_", "-")]


def test_closures_and_suggestions_are_answered(web, monkeypatch):
    # The page thanks for these, and says a venue is gone, only on such an answer.
    venue = _payload()["bars"][0]["id"]
    assert _ask(web, "terracer_closed", {"venue": venue, "closed": True}) == {"venue": venue, "closed": True}
    assert "error" in _ask(web, "terracer_closed", {"venue": "nowhere", "closed": True})
    assert _ask(web, "terracer_suggest", {"venue": venue, "name": "Mead", "cents": 850}) == {"venue": venue}
    assert "error" in _ask(web, "terracer_suggest", {"venue": venue, "name": " "})

    def fail(row):
        raise OSError("no database")

    monkeypatch.setattr(web.STORE, "add_closure", fail)
    monkeypatch.setattr(web.STORE, "add_suggestion", fail)
    assert _ask(web, "terracer_closed", {"venue": venue, "closed": True})["error"] == web.NOT_SAVED
    assert _ask(web, "terracer_suggest", {"venue": venue, "name": "Mead"})["error"] == web.NOT_SAVED


def test_app_module_defines_app(web):
    m = web
    from shiny import App

    assert isinstance(m.app, App)
    # Prices are taken for the venues on the page, and for those only.
    venue = _payload()["bars"][0]["id"]
    assert m.BOOK.submit(venue, "beer", 750, "visit")[0] == "report"
    assert m.BOOK.snapshot() == {venue: {"beer": m.BOOK.current(venue, "beer")}}
    assert all((WWW / name).exists() for name in ("terracer.js", "terracer.css", "terracer-layers.js"))
    head = "".join(str(dep.head) for dep in m.app_ui.render()["dependencies"])
    assert 'name="format-detection" content="telephone=no"' in head
    assert m.MAP_URL.endswith(m.MAP_FILE + "?v=" + m.hashlib.md5(m.D.map_json().encode()).hexdigest()[:8])
    assert f'data-map="{m.MAP_URL}"' in str(m.app_ui)
    assert m.TREES_URL.endswith(m.TREES_FILE + "?v=" + m.hashlib.md5(m.D.trees_json().encode()).hexdigest()[:8])
    assert f'data-trees="{m.TREES_URL}"' in str(m.app_ui)
    # The layer drawer is a page script (for phones) and the worker's script (for wide windows).
    page = str(m.app_ui)
    assert 'data-layers="terracer-layers.js?v=' in page
    assert page.index('src="terracer-layers.js?v=') < page.index('src="terracer.js?v=')


def test_trees_round_trip_three_characters_each():
    D = _data()
    packed = D.build_trees()
    trees = D.load_trees()
    assert len(trees) > 50000 and len(packed["trees"]) == 3 * len(trees)
    assert len(packed["counts"]) % (2 * packed["cols"]) == 0
    origin = [round(v) for v in D._origin()]
    expected = sorted((int(x) - origin[0], int(y) - origin[1], round(float(r), 1)) for x, y, r in zip(trees["x"], trees["y"], trees["r"]))
    assert sorted((x, y, round(r, 1)) for x, y, r in D.decode_trees(packed)) == expected
    # Text only, so it sits in JSON without escapes.
    assert set(packed["trees"]) <= set(D._SIXTY_FOUR)


def test_trees_stay_inside_the_map():
    D = _data()
    x0, y0, x1, y1 = D.build_map()["bounds"]
    for x, y, r in D.decode_trees(D.build_trees())[::97]:
        assert x0 - 1 <= x <= x1 + 1 and y0 - 1 <= y <= y1 + 1 and 2.0 <= r <= 8.3


def test_the_map_is_whole_without_trees(tmp_path, monkeypatch):
    _fixture(tmp_path, [{"id": "a", "name": "A"}], ["a"], ["a"])
    (tmp_path / "processed" / "map_trees.parquet").unlink()
    D = _data_at(tmp_path, monkeypatch)
    assert D.build_trees()["trees"] == "" and D.build_trees()["cols"] == 0
    assert json.loads(D.trees_json())["counts"] == ""


def test_map_bounds_reach_the_water():
    # The sea is drawn out to the map's edge, past the last building.
    D = _data()
    geometry = D.build_map()
    blocks = [ring for _, rings in D.decode_layer(geometry["blocks"], 1) for ring in rings]
    southmost_building = min(y for ring in blocks for _, y in ring)
    assert geometry["bounds"][1] < southmost_building


def _fixture(tmp_path, venues, shadow_ids, point_ids):
    """A tiny data folder: the real map and sunshine, chosen venues and shadow rows."""
    import shutil

    for name in ("processed",):
        shutil.copytree(REPO / "data" / name, tmp_path / name)
    (tmp_path / "shadows").mkdir()
    features = [
        {"type": "Feature", "properties": props, "geometry": {"type": "Point", "coordinates": [24.95 + i * 1e-3, 60.184]}}
        for i, props in enumerate(venues)
    ]
    (tmp_path / "terraces.geojson").write_text(json.dumps({"type": "FeatureCollection", "features": features}))
    shadows = pd.read_parquet(REPO / "data" / "shadows" / "terrace_shadows.parquet")
    times = sorted(shadows["datetime"].unique())
    rows = [{"terrace_id": i, "datetime": t, "in_sun": True, "sun_fraction": 1.0} for i in shadow_ids for t in times]
    pd.DataFrame(rows).to_parquet(tmp_path / "shadows" / "terrace_shadows.parquet")
    points = [{"terrace_id": i, "point_idx": 0, "lon": 24.95, "lat": 60.184} for i in point_ids]
    pd.DataFrame(points).to_parquet(tmp_path / "shadows" / "terrace_points.parquet")


def _data_at(tmp_path, monkeypatch):
    monkeypatch.setenv("TERRACER_DATA_DIR", str(tmp_path))
    return _load("terracer_data_fixture", DATA_PATH)


def test_data_dir_can_be_overridden(tmp_path, monkeypatch):
    venues = [{"id": "a", "name": "A", "hours_json": '{"Mon":[600,1320]}'}]
    _fixture(tmp_path, venues, ["a"], ["a"])
    D = _data_at(tmp_path, monkeypatch)
    assert D.DATA_DIR == tmp_path
    assert [b["id"] for b in D.build_payload()["bars"]] == ["a"]


def test_unknown_hours_are_open_all_day_and_flagged(tmp_path, monkeypatch):
    closed = json.dumps({day: None for day in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")})
    venues = [
        {"id": "known", "name": "Known", "hours_json": '{"Mon":[600,1320],"Sun":[600,120]}'},
        {"id": "missing", "name": "Missing"},
        {"id": "empty", "name": "Empty", "hours_json": ""},
        {"id": "closed", "name": "Closed", "hours_json": closed},
    ]
    ids = [v["id"] for v in venues]
    _fixture(tmp_path, venues, ids, ids)
    bars = {b["id"]: b for b in _data_at(tmp_path, monkeypatch).build_payload()["bars"]}
    assert "u" not in bars["known"] and bars["known"]["h"][0] == [600, 1320] and bars["known"]["h"][6] == [600, 1440]
    assert bars["known"]["h"][1] is None
    for bar in (bars["missing"], bars["empty"]):
        assert bar["u"] == 1 and bar["h"] == [[0, 1440]] * 7
    assert "u" not in bars["closed"] and bars["closed"]["h"] == [None] * 7


def test_venues_without_shadow_rows_are_skipped(tmp_path, monkeypatch, capsys):
    venues = [
        {"id": "ok", "name": "Ok", "hours_json": '{"Mon":[600,1320]}'},
        {"id": "no_rows", "name": "No rows", "hours_json": '{"Mon":[600,1320]}'},
        {"id": "no_points", "name": "No points", "hours_json": '{"Mon":[600,1320]}'},
    ]
    _fixture(tmp_path, venues, ["ok", "no_points"], ["ok", "no_rows"])
    payload = _data_at(tmp_path, monkeypatch).build_payload()
    assert [b["id"] for b in payload["bars"]] == ["ok"]
    assert all(len(row["s"]) == 1 for row in payload["dates"])
    err = capsys.readouterr().err
    assert "No rows (no_rows)" in err and "No points (no_points)" in err


def test_partial_shadow_rows_are_skipped(tmp_path, monkeypatch, capsys):
    venues = [{"id": "ok", "name": "Ok"}, {"id": "partial", "name": "Partial"}]
    _fixture(tmp_path, venues, ["ok", "partial"], ["ok", "partial"])
    path = tmp_path / "shadows" / "terrace_shadows.parquet"
    shadows = pd.read_parquet(path)
    shadows.drop(shadows.index[shadows["terrace_id"] == "partial"][:5]).to_parquet(path)
    payload = _data_at(tmp_path, monkeypatch).build_payload()
    assert [b["id"] for b in payload["bars"]] == ["ok"]
    assert "Partial (partial)" in capsys.readouterr().err


def test_north_edge_land_is_listed():
    D = _data()
    geometry = D.build_map()
    x0, _, x1, _ = geometry["bounds"]
    assert geometry["north"], "the city carries on north of the map"
    for west, east in geometry["north"]:
        assert x0 <= west < east <= x1
    # Water at the edge is left out: a bay reaches the north-east corner.
    assert sum(east - west for west, east in geometry["north"]) < x1 - x0


def test_north_edge_helper_splits_at_water():
    D = _data()
    bay = [[(40, 80), (60, 80), (60, 120), (40, 120)]]
    assert D._land_along_north_edge([bay], [0, 0, 100, 100]) == [[0, 40], [60, 100]]
    assert D._land_along_north_edge([], [0, 0, 100, 100]) == [[0, 100]]
    assert D._land_along_north_edge([[[(-5, 90), (105, 90), (105, 110), (-5, 110)]]], [0, 0, 100, 100]) == []
