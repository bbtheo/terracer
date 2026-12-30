"""Opening-hours parser and OSM venue merge (no network)."""
from __future__ import annotations

import json

import pytest
from shapely.geometry import box

from src.core.opening_hours import ROUND_THE_CLOCK, hours_to_json, parse_opening_hours
from src.preprocessing import fetch_venues as fv


def week(text):
    parsed = parse_opening_hours(text)
    assert parsed.known, parsed.reason
    return [parsed.hours[d] for d in range(7)]


def test_simple_ranges_and_lists():
    assert week("Mo-Fr 10:00-18:00; Sa,Su 11:00-16:00") == [(600, 1080)] * 5 + [(660, 960)] * 2


def test_days_not_named_are_closed():
    assert week("Mo-Fr 07:30-16:00") == [(450, 960)] * 5 + [None, None]


def test_wraparound_day_range():
    hours = week("Su-Tu 14:00-24:00, We-Sa 14:00-02:00")
    assert hours[6] == hours[0] == hours[1] == (840, 1440)
    assert hours[2] == hours[5] == (840, 120)


def test_later_rule_overrides_named_days():
    hours = week("Mo-Fr 09:00-21:00; Fr 09:00-22:00; Sa 10:00-22:00; Sa 10:00-21:00")
    assert hours[3] == (540, 1260)
    assert hours[4] == (540, 1320)
    assert hours[5] == (600, 1260)


def test_off_and_closed_override():
    hours = week("Mo-Fr 09:00-20:00; Sa-Su 11:00-20:00; We closed")
    assert hours[2] is None and hours[1] == (540, 1200)
    assert week("Tu-Fr 17:00-22:00; Sa 16:00-23:00; Su,Mo off")[0] is None


def test_off_everywhere_is_closed_all_week_not_unknown():
    parsed = parse_opening_hours("off")
    assert parsed.known and all(v is None for v in parsed.hours.values())


@pytest.mark.parametrize(
    "text",
    ["24/7", "Mo-Su 00:00-24:00", "00:00-24:00", "Mo-Su 00:00-00:00", "Mo-Su 10:00-10:00",
     "Mo-Fr 00:00-24:00; Sa,Su 00:00-24:00; PH off", "Mo-Fr 00:00-24:00"],
)
def test_round_the_clock_is_unknown(text):
    parsed = parse_opening_hours(text)
    assert not parsed.known and parsed.reason == ROUND_THE_CLOCK
    assert hours_to_json(parsed.hours) is None


def test_one_full_day_among_ordinary_ones_is_kept():
    hours = week("Mo-Th 10:00-22:00; Fr 10:00-24:00; Sa 00:00-24:00; Su 00:00-20:00")
    assert hours[5] == (0, 1440) and hours[0] == (600, 1320)


def test_past_midnight_written_small():
    assert week("Mo-Su 16:00-02:00")[0] == (960, 120)
    assert week("Fr-Sa 10:00-25:30")[4] == (600, 90)
    assert week("Mo-Su 22:00-26:00")[0] == (1320, 120)


def test_midnight_close_is_1440():
    assert week("Mo-Su 16:00-00:00")[0] == (960, 1440)
    assert week("Mo-Su 16:00-24:00")[0] == (960, 1440)


def test_open_ended():
    assert week("Mo-Su 16:00+")[0] == (960, None)


def test_rule_without_day_applies_every_day():
    assert week("14:00-02:00") == [(840, 120)] * 7
    hours = week("16:00-23:00; Fr-Sa 15:00-24:00; PH off")
    assert hours[0] == (960, 1380) and hours[4] == (900, 1440)


def test_ph_rules_ignored_rest_kept():
    parsed = parse_opening_hours("Mo-Fr 07:30-18:00; Sa 10:00-17:00; Su,PH off")
    assert parsed.known and parsed.hours[6] is None and parsed.hours[5] == (600, 1020)
    assert any("PH" in n for n in parsed.notes)
    assert week("Mo-Su,PH 10:30-17:00") == [(630, 1020)] * 7


def test_split_spans_join_earliest_to_latest():
    parsed = parse_opening_hours("Mo-We 11:00-14:30,17:00-23:00; Th,Fr 11:00-23:00; Sa 13:00-23:00")
    assert parsed.hours[0] == (660, 1380)
    assert parsed.notes  # approximation is reported
    # with spaces after the comma
    assert week("Tu-Fr 11:00-14:00, 17:00-23:00; Sa 15:00-23:00")[1] == (660, 1380)


def test_comma_separated_rules_are_additive():
    hours = week("Mo-Fr 06:30-10:00, Sa,Su 07:30-11:30, Sa 17:00-23:00, Mo-Fr 18:00-23:00")
    assert hours[0] == (390, 1380)
    assert hours[5] == (450, 1380)
    assert hours[6] == (450, 690)
    assert week("Tu-Th 15:00-03:00, Fr 15:00-04:00, Sa 12:00-04:00")[5] == (720, 240)


def test_after_midnight_tails_fold_into_previous_night():
    hours = week(
        "Mo-We 11:00-24:00; Th,Fr 00:00-02:00,11:00-24:00; Sa 00:00-03:00,11:00-24:00; "
        "Su 00:00-03:00,11:00-22:00"
    )
    assert hours == [(660, 1440), (660, 1440), (660, 120), (660, 120), (660, 180), (660, 180), (660, 1320)]
    hours = week("Mo-Th 12:00-24:00, Tu-Fr 00:00-01:00, Fr,Sa 12:00-24:00, Sa,Su 00:00-03:00, Su 12:00-24:00")
    assert hours[0] == (720, 60) and hours[4] == (720, 180) and hours[6] == (720, 1440)


def test_dated_exceptions_ignored_when_base_exists():
    parsed = parse_opening_hours(
        "Mo-Tu 10:00-21:00; We-Th 10:00-22:00; Fr-Sa 10:00-25:30; Su 12:00-20:00; "
        "Oct 31: 11:00-19:00; Dec 24: 09:00-14:00; Dec 25: off"
    )
    assert parsed.known and parsed.hours[4] == (600, 90)
    assert any("seasonal" in n for n in parsed.notes)
    assert week("Mo-Fr 12:00-23:00; Jun 21 - Aug 13 off; PH off")[0] == (720, 1380)


def test_base_rule_kept_under_summer_override():
    assert week("Mo-Fr 10:00-18:00; Jun-Aug Mo-Fr 10:00-22:00")[0] == (600, 1080)


@pytest.mark.parametrize(
    "text",
    [
        "May 02-Aug 16 10:00-18:00; Aug 17-Sep 30 Fr-Su 10:00-18:00",
        "Jun-Aug Mo,Tu 14:00-24:00, Jun-Aug We-Sa 14:00-02:00, Jun-Aug Su 14:00-20:00",
        "Sep-May Tu-Fr 08:00-17:30; Sep-May Sa 09:00-16:30; Jun-Aug Mo-Su 09:00-16:30",
        'Jun-Jul: Mo-Fr,Su 15:00-22:00; Aug: Sa 13:00-23:00 open "Weather permitting"; Jan-May: closed',
        "week 22-35 Mo-Su 10:00-20:00",
        "Mo-Su sunrise-sunset",
        "Mo-Fr 10:00-18:00 || Sa 10:00-14:00",
        "Mo-Fr[1] 10:00-18:00",
        '"by appointment"',
        "Mo-Fr 9-17",
        "Mo-Fr 10.00-18.00",
        "",
        None,
    ],
)
def test_unrepresentable_strings_are_unknown(text):
    parsed = parse_opening_hours(text)
    assert not parsed.known
    assert hours_to_json(parsed.hours) is None


def test_comments():
    hours = week('Mo "with reservation"; Tu-Fr 16:00-01:30; Sa 14:00-01:30; Su 16:00-01:30')
    assert hours[0] is None and hours[1] == (960, 90)
    parsed = parse_opening_hours('Mo-Fr 11:30-23:00; Sa 13:00-23:00; "Closing hour approximate"; PH off')
    assert parsed.known and parsed.hours[0] == (690, 1380) and parsed.notes
    assert not parse_opening_hours('Mo "summer only"; Tu-Fr 10:00-18:00').known


def test_hours_json_matches_app_format():
    text = hours_to_json(parse_opening_hours("Mo-Th 16:00-23:00; Fr-Sa 16:00-02:00").hours)
    data = json.loads(text)
    assert list(data) == ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    assert data["Mon"] == [960, 1380] and data["Fri"] == [960, 120] and data["Sun"] is None
    from src.app.data import _parse_week_hours

    assert _parse_week_hours(text)[4] == (960, 120)


# --- venue merge -------------------------------------------------------------

AREA = box(25490000, 6660000, 25510000, 6690000)


def node(osm_id, name, lat, lon, **tags):
    return {
        "type": "node",
        "id": osm_id,
        "lat": lat,
        "lon": lon,
        "tags": {"name": name, "amenity": "cafe", "outdoor_seating": "yes", **tags},
    }


def curated(venue_id, name, lat, lon):
    return {
        "type": "Feature",
        "properties": {"id": venue_id, "name": name, "address": "x", "maps_url": "u", "amenity": "pub",
                       "hours_text": "t", "hours_json": "{}"},
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
    }


def test_filters_seating_name_and_area():
    elements = [
        node(1, "A", 60.17, 24.94),
        node(2, "B", 60.17, 24.94, outdoor_seating="no"),
        {"type": "node", "id": 3, "lat": 60.17, "lon": 24.94, "tags": {"amenity": "cafe", "outdoor_seating": "yes"}},
        node(4, "C", 60.17, 24.94, amenity="fast_food"),
        node(5, "D", 61.5, 24.94),
        {"type": "way", "id": 6, "center": {"lat": 60.171, "lon": 24.941},
         "tags": {"name": "E", "amenity": "bar", "outdoor_seating": "sidewalk"}},
    ]
    venues = fv.elements_to_venues(elements, AREA)
    # Every named venue of the right kind in the area is a candidate; only the
    # seated ones are listed without a permit.
    assert [(v.osm_id, v.seated) for v in venues] == [("node/1", True), ("node/2", False), ("way/6", True)]
    out, _ = fv.build({"type": "FeatureCollection", "features": []}, {"elements": elements}, AREA)
    assert [(f["properties"]["osm_id"], f["properties"]["basis"]) for f in out["features"]] == [
        ("node/1", "outdoor_seating"), ("way/6", "outdoor_seating")
    ]


def test_merge_keeps_curated_and_collapses_duplicates():
    collection = {"type": "FeatureCollection", "features": [curated("kuikka", "Kuikka", 60.1830, 24.9500)]}
    payload = {
        "elements": [
            node(10, "Ravintola Kuikka", 60.18301, 24.95005, amenity="pub"),  # same as curated
            node(11, "Robert's Coffee", 60.1700, 24.9400, **{"addr:street": "Mannerheimintie"}),
            node(12, "Robert's Coffee", 60.1650, 24.9300, **{"addr:street": "Bulevardi"}),
            node(13, "Kahvila Sävy", 60.1600, 24.9450, opening_hours="Mo-Fr 08:00-16:00"),
            {"type": "way", "id": 14, "center": {"lat": 60.16005, "lon": 24.94505},
             "tags": {"name": "Kahvila Sävy", "amenity": "cafe", "outdoor_seating": "yes"}},
        ]
    }
    out, report = fv.build(collection, payload, AREA)
    props = [f["properties"] for f in out["features"]]
    assert props[0]["id"] == "kuikka" and props[0]["source"] == "curated" and props[0]["osm_id"] is None
    assert props[0]["hours_json"] == "{}"
    assert props[0]["basis"] is None and props[0]["level"] is None
    ids = {p["osm_id"]: p["id"] for p in props[1:]}
    assert set(ids) == {"node/11", "node/12", "node/13"}  # node/10 merged, way/14 collapsed
    assert ids["node/11"] == "roberts_coffee_mannerheimintie"
    assert ids["node/12"] == "roberts_coffee_bulevardi"
    assert ids["node/13"] == "kahvila_savy"
    savy = next(p for p in props if p["osm_id"] == "node/13")
    assert json.loads(savy["hours_json"])["Mon"] == [480, 960] and savy["hours_text"] == "Mo-Fr 08:00-16:00"
    assert next(p for p in props if p["osm_id"] == "node/11")["hours_json"] is None
    assert len(report["merged"]) == 1 and len(report["collapsed"]) == 1


def test_rerun_keeps_ids_and_replaces_osm_rows():
    collection = {"type": "FeatureCollection", "features": [curated("kuikka", "Kuikka", 60.1830, 24.9500)]}
    first_payload = {"elements": [node(20, "Sävy", 60.1600, 24.9450)]}
    first, _ = fv.build(collection, first_payload, AREA)
    assert first["features"][1]["properties"]["id"] == "savy"

    # A second venue of the same name appears and the old one moves slightly:
    # the old one keeps its id, the new one is disambiguated.
    second_payload = {
        "elements": [
            node(20, "Sävy", 60.16001, 24.9450),
            node(21, "Sävy", 60.1700, 24.9300, **{"addr:street": "Fredrikinkatu"}),
        ]
    }
    second, _ = fv.build(first, second_payload, AREA)
    ids = {f["properties"]["osm_id"]: f["properties"]["id"] for f in second["features"]}
    assert ids["node/20"] == "savy" and ids["node/21"] == "savy_fredrikinkatu"
    assert sum(f["properties"]["source"] == "curated" for f in second["features"]) == 1
    assert len(second["features"]) == 3

    third, _ = fv.build(second, {"elements": []}, AREA)
    assert [f["properties"]["id"] for f in third["features"]] == ["kuikka"]


def test_address_and_slug():
    assert fv.format_address({"addr:street": "Hämeentie", "addr:housenumber": "50", "addr:postcode": "00500",
                              "addr:city": "Helsinki"}) == "Hämeentie 50, 00500 Helsinki"
    assert fv.format_address({"addr:street": "Hämeentie"}) == "Hämeentie"
    assert fv.format_address({}) is None
    assert fv.slugify("Fat Tony's") == "fat_tonys"
    assert fv.slugify("Café Talo") == "cafe_talo"


# --- permit polygons ---------------------------------------------------------

import geopandas as gpd  # noqa: E402
from shapely.geometry import Point  # noqa: E402

from src.preprocessing import fetch_terrace_polygons as ftp  # noqa: E402
from src.preprocessing.permit_matching import match_permits  # noqa: E402


def test_street_words_do_not_make_neighbours_alike():
    assert ftp.name_similarity("Deliberi Keskuskatu", "Iguana Keskuskatu") < ftp.MIN_NAME_SIMILARITY
    assert ftp.name_similarity("Fazer Café Kluuvikatu 3", "Karl Fazer Café") == 1.0
    assert ftp.name_similarity("Terassialue Bar Toveri", "Toveri") == 1.0
    assert ftp.permit_name("Terassialueet: Oluthuone Haavi") == "Oluthuone Haavi"


def _square(x, y, size=3.0):
    return box(x, y, x + size, y + size)


def test_each_permit_goes_to_one_venue_and_kinds_stay_apart():
    # Three pubs in one building, one permit each; a summer and a winter permit for one of them.
    terraces = gpd.GeoDataFrame(
        {"id": ["henrys", "rocks", "corner"], "name": ["Henry's Pub", "On The Rocks", "Public Corner"]},
        geometry=[Point(25496000, 6672000), Point(25496005, 6672000), Point(25496010, 6672000)],
        crs="EPSG:3879",
    )
    permits = gpd.GeoDataFrame(
        {
            "permit_id": ["P1", "P2", "P3"],
            "permit_name": ["Henry's Pub Helsinki", "On The Rocks", "On The Rocks"],
            "permit_kind": [ftp.WINTER, ftp.WINTER, ftp.SUMMER],
            "rental_ends": [None, None, None],
        },
        geometry=[_square(25496000, 6671990), _square(25496005, 6671990), _square(25496005, 6671985)],
        crs="EPSG:3879",
    )
    fresh, _ = ftp.match_to_terraces(permits, terraces, "2026-11-28")
    pairs = sorted(zip(fresh["terrace_id"], fresh["permit_kind"], fresh["permit_count"]))
    assert pairs == [("henrys", ftp.WINTER, 1), ("rocks", ftp.SUMMER, 1), ("rocks", ftp.WINTER, 1)]

    merged, log = ftp.merge_with_existing([], fresh, {"henrys", "rocks", "corner"})
    kinds = {f["properties"]["terrace_id"]: f["properties"]["permit_kind"] for f in merged}
    assert kinds == {"henrys": ftp.WINTER, "rocks": ftp.SUMMER}


def _feature(terrace_id, kind, fetched, x):
    return {
        "type": "Feature",
        "properties": {"terrace_id": terrace_id, "permit_kind": kind, "fetched": fetched},
        "geometry": {"type": "Polygon", "coordinates": [[[x, 60.0], [x + 1e-4, 60.0], [x, 60.0001], [x, 60.0]]]},
    }


def test_merge_keeps_old_summer_over_fresh_winter_and_refreshes_same_kind():
    existing = [
        _feature("a", ftp.SUMMER, "2026-06-18", 24.0),
        _feature("b", ftp.WINTER, "2025-12-01", 24.1),
        _feature("gone", ftp.SUMMER, "2026-06-18", 24.2),
        {"type": "Feature", "properties": {"terrace_id": "legacy"},
         "geometry": _feature("x", None, None, 24.3)["geometry"]},
    ]
    existing = [dict(f, properties=dict(f["properties"])) for f in existing]
    for f in existing:
        f["properties"].setdefault("permit_kind", ftp.LEGACY_KIND)
        f["properties"].setdefault("fetched", ftp.LEGACY_FETCHED)
    fresh = gpd.GeoDataFrame(
        {"terrace_id": ["a", "b"], "permit_kind": [ftp.WINTER, ftp.WINTER], "fetched": ["2026-11-28"] * 2},
        geometry=[Point(24.0, 60.0).buffer(1e-4), Point(24.1, 60.0).buffer(1e-4)],
        crs="EPSG:4326",
    )
    merged, log = ftp.merge_with_existing(existing, fresh, {"a", "b", "legacy"})
    by_id = {f["properties"]["terrace_id"]: f["properties"] for f in merged}
    assert by_id["a"]["permit_kind"] == ftp.SUMMER and by_id["a"]["fetched"] == "2026-06-18"
    assert by_id["b"]["fetched"] == "2026-11-28"
    assert by_id["legacy"]["permit_kind"] == ftp.SUMMER
    assert "gone" not in by_id and log["dropped"] == ["gone"]
    assert log["stale_kept"] == ["a"] and log["replaced"] == ["b"]


# --- permits as evidence of a terrace -----------------------------------------

def _local(lat, lon):
    point = gpd.GeoSeries([Point(lon, lat)], crs="EPSG:4326").to_crs("EPSG:3879").iloc[0]
    return point.x, point.y


def permits_at(*rows):
    """rows: (permit_id, name, lat, lon, dx_m) -> permits as fetched, a 4 m
    square `dx_m` metres east of the point."""
    geoms, records = [], []
    for permit_id, name, lat, lon, dx in rows:
        x, y = _local(lat, lon)
        geoms.append(_square(x + dx, y - 2, 4.0))
        records.append({"permit_id": permit_id, "permit_name": name, "permit_kind": ftp.WINTER,
                        "district": None, "address": f"addr {permit_id}", "status": None, "rental_ends": None})
    return gpd.GeoDataFrame(records, geometry=geoms, crs="EPSG:3879").to_crs("EPSG:4326")


def untagged(osm_id, name, lat, lon, **tags):
    element = node(osm_id, name, lat, lon, **tags)
    element["tags"].pop("outdoor_seating")
    element["tags"].update(tags)
    return element


EMPTY = {"type": "FeatureCollection", "features": []}


def test_permit_brings_in_untagged_venues_and_nothing_else():
    collection = {"type": "FeatureCollection", "features": [curated("kuikka", "Kuikka", 60.1830, 24.9500)]}
    payload = {
        "elements": [
            node(1, "Seated Cafe", 60.1700, 24.9400),
            untagged(2, "Hotel Kämp", 60.1680, 24.9470, amenity="restaurant"),
            node(3, "Manala", 60.1730, 24.9300, outdoor_seating="no", amenity="restaurant"),
            untagged(4, "Kosmos", 60.1650, 24.9420),  # no permit: stays out
            # 65 m east of the curated bar, so not merged into it, and loses the
            # permit to it: both names fit fully and the bar is nearer.
            untagged(5, "Kuikka Kitchen", 60.1830, 24.95117),
        ]
    }
    permits = permits_at(
        ("P1", "Hotel Kämp", 60.1680, 24.9470, 5.0),
        ("P2", "Ravintola Manala", 60.1730, 24.9300, 10.0),
        ("P3", "Ravintola Kuikka", 60.1830, 24.9500, 20.0),
        ("P4", "Nobody Here", 60.1600, 24.9300, 0.0),
        ("P5", "Kosmos", 60.1650, 24.9420, 80.0),  # too far away
    )
    out, report = fv.build(collection, payload, AREA, permits)
    basis = {f["properties"]["osm_id"]: f["properties"]["basis"] for f in out["features"][1:]}
    assert basis == {"node/1": "outdoor_seating", "node/2": "permit", "node/3": "permit"}
    assert {o: [e.permit_id for e in ev] for o, ev in report["evidence"].items()} == {
        "node/2": ["P1"], "node/3": ["P2"]
    }
    assert [permits.iloc[i]["permit_id"] for i in report["unmatched_permits"]] == ["P4", "P5"]
    assert out["features"][0]["properties"]["id"] == "kuikka"
    assert not report["merged"]  # Kuikka Kitchen was a candidate, not a duplicate
    # Without the curated bar the same permit would have listed it.
    _, alone = fv.build(EMPTY, payload, AREA, permits)
    assert [e.permit_id for e in alone["evidence"]["node/5"]] == ["P3"]


def test_permit_goes_to_one_venue_only():
    payload = {
        "elements": [
            untagged(1, "Henry's Pub", 60.1700, 24.9400, amenity="pub"),
            untagged(2, "Henry's Pub Kitchen", 60.17002, 24.9400, amenity="pub"),
        ]
    }
    out, _ = fv.build(EMPTY, payload, AREA, permits_at(("P1", "Henry's Pub Helsinki", 60.1700, 24.9400, 2.0)))
    assert [f["properties"]["osm_id"] for f in out["features"]] == ["node/1"]


def test_exact_tie_goes_to_a_listed_venue():
    # Two venues at one point with equally good names: the seated one takes the
    # permit, so the permit adds no second venue.
    payload = {
        "elements": [
            untagged(1, "Panorama Bistro", 60.1700, 24.9400),
            node(2, "Panorama Bar", 60.1700, 24.9400),
        ]
    }
    out, report = fv.build(EMPTY, payload, AREA, permits_at(("P1", "Panorama", 60.1700, 24.9400, 2.0)))
    assert [f["properties"]["osm_id"] for f in out["features"]] == ["node/2"]
    assert report["evidence"] == {"node/2": [report["evidence"]["node/2"][0]]}


def test_venue_listed_by_permit_stays_while_its_polygon_is_on_disk():
    payload = {"elements": [untagged(1, "Shelter", 60.1700, 24.9400, amenity="bar")]}
    first, _ = fv.build(EMPTY, payload, AREA, permits_at(("P1", "Shelter", 60.1700, 24.9400, 2.0)))
    assert [f["properties"]["id"] for f in first["features"]] == ["shelter"]

    # The permit lapses for the season; its polygon is still on disk.
    kept, report = fv.build(first, payload, AREA, permits_at(), polygon_ids={"shelter"})
    assert [(f["properties"]["id"], f["properties"]["basis"]) for f in kept["features"]] == [("shelter", "permit")]
    assert report["evidence"] == {} and report["on_disk"] == {"node/1"}

    dropped, _ = fv.build(first, payload, AREA, permits_at(), polygon_ids=set())
    assert dropped["features"] == []


def test_seated_element_wins_a_merge_with_an_untagged_twin():
    payload = {
        "elements": [
            node(1, "Kahvila Sävy", 60.1600, 24.9450),
            {"type": "way", "id": 2, "center": {"lat": 60.16005, "lon": 24.94505},
             "tags": {"name": "Kahvila Sävy", "amenity": "cafe", "opening_hours": "Mo-Fr 08:00-16:00"}},
        ]
    }
    out, report = fv.build(EMPTY, payload, AREA)
    props = [f["properties"] for f in out["features"]]
    assert [(p["osm_id"], p["basis"]) for p in props] == [("node/1", "outdoor_seating")]
    assert report["collapsed"][0][1].osm_id == "way/2"


def test_polygon_script_matches_the_same_venues():
    payload = {
        "elements": [
            node(1, "Seated Cafe", 60.1700, 24.9400),
            untagged(2, "Hotel Kämp", 60.1680, 24.9470, amenity="restaurant"),
            untagged(3, "Kämp Garden", 60.16805, 24.9470, amenity="restaurant"),
        ]
    }
    permits = permits_at(("P1", "Hotel Kämp", 60.1680, 24.9470, 5.0), ("P2", "Seated Cafe", 60.1700, 24.9400, 1.0))
    out, report = fv.build(EMPTY, payload, AREA, permits)
    ids = {f["properties"]["osm_id"]: f["properties"]["id"] for f in out["features"]}
    terraces = gpd.GeoDataFrame.from_features(out["features"], crs="EPSG:4326")
    fresh, _ = ftp.match_to_terraces(permits, terraces, "2026-11-28")
    assert dict(zip(fresh["permit_id"], fresh["terrace_id"])) == {"P1": ids["node/2"], "P2": ids["node/1"]}


def test_match_respects_distance_limit():
    venues = gpd.GeoDataFrame({"name": ["Toveri"]}, geometry=[Point(25496000, 6672000)], crs="EPSG:3879")
    near = gpd.GeoDataFrame({"permit_name": ["Toveri", "Toveri"]},
                            geometry=[_square(25496059, 6672000, 1.0), _square(25496061, 6672000, 1.0)],
                            crs="EPSG:3879")
    matches = match_permits(near, venues)
    assert [(m.permit, m.venue, round(m.distance_m)) for m in matches] == [(0, 0, 59)]


@pytest.mark.parametrize(
    "tag, level",
    [("0", 0), ("14", 14), ("-1", -1), ("2.5", 2.5), ("0;1", 1), ("-1;0", 0), ("-1-1", 1), (" 2 ", 2),
     ("G", None), ("roof", None), ("1;x", None), ("", None), (None, None)],
)
def test_parse_level(tag, level):
    assert fv.parse_level(tag) == level
    assert type(fv.parse_level(tag)) is type(level)


def test_level_property_carries_the_tag():
    payload = {"elements": [node(1, "Ateljée Bar", 60.1680, 24.9400, level="14"), node(2, "Street", 60.17, 24.94)]}
    out, _ = fv.build(EMPTY, payload, AREA)
    assert {f["properties"]["osm_id"]: f["properties"]["level"] for f in out["features"]} == {
        "node/1": 14, "node/2": None
    }


def test_overrides_file_is_applied():
    import geopandas as gpd

    from src.core.overrides import load_overrides

    overrides = load_overrides()
    venues = gpd.read_file("data/terraces.geojson")
    # Excluded venues stay out of the list, and every hand-placed spot names a listed venue.
    assert not set(venues["osm_id"].dropna()) & overrides.excluded_osm_ids
    assert set(overrides.terrace_points) | set(overrides.terrace_outlines) <= set(venues["id"])
    for lon, lat in overrides.terrace_points.values():
        assert 24.8 < lon < 25.1 and 60.1 < lat < 60.25
    # Hours set by hand name a listed venue, read as a full week and are what the list holds.
    rows = venues.set_index("osm_id")
    for osm_id, text in overrides.hours.items():
        parsed = parse_opening_hours(text)
        assert parsed.known and not parsed.notes, (osm_id, text, parsed.reason, parsed.notes)
        assert rows.loc[osm_id, "hours_text"] == text
        assert rows.loc[osm_id, "hours_json"] == hours_to_json(parsed.hours)
    # A venue renamed by hand is listed under its new name.
    for osm_id, name in overrides.names.items():
        assert rows.loc[osm_id, "name"] == name


def test_missing_overrides_file_means_no_overrides(tmp_path):
    from src.core.overrides import load_overrides

    overrides = load_overrides(tmp_path / "nothing.json")
    assert not overrides.excluded_osm_ids and not overrides.terrace_points


def test_hand_listed_venues_get_in_without_a_tag_or_the_area():
    from shapely.geometry import box

    from src.preprocessing.fetch_venues import BASIS_LISTED, elements_to_venues, overpass_query, select_venues

    area = gpd.GeoSeries([box(24.90, 60.15, 24.95, 60.19)], crs="EPSG:4326").to_crs("EPSG:3879").iloc[0]
    elements = [
        {"type": "node", "id": 1, "lat": 60.17, "lon": 24.93, "tags": {"name": "Inside, untagged", "amenity": "bar"}},
        {"type": "way", "id": 2, "center": {"lat": 60.18, "lon": 24.995}, "tags": {"name": "Island terrace", "amenity": "restaurant"}},
        {"type": "node", "id": 3, "lat": 60.18, "lon": 24.996, "tags": {"name": "Neighbour", "amenity": "cafe", "outdoor_seating": "yes"}},
        {"type": "node", "id": 4, "lat": 60.17, "lon": 24.931, "tags": {"name": "Club with a yard", "amenity": "nightclub"}},
        {"type": "node", "id": 5, "lat": 60.17, "lon": 24.932, "tags": {"name": "Another club", "amenity": "nightclub", "outdoor_seating": "yes"}},
    ]
    listed = frozenset({"way/2", "node/4"})
    venues = elements_to_venues(elements, area, listed)
    # The neighbour is outside the area and not listed; a nightclub gets in only by hand.
    assert {v.osm_id for v in venues} == {"node/1", "way/2", "node/4"}
    chosen = select_venues(venues, {}, set(), listed)
    assert [(v.osm_id, v.basis) for v in chosen] == [("way/2", BASIS_LISTED), ("node/4", BASIS_LISTED)]
    assert "way(id:2);" in overpass_query((60.1, 24.9, 60.2, 25.0), also=listed)


def test_tree_crowns_fill_an_outline():
    import numpy as np
    from shapely.geometry import Point, box

    from src.preprocessing.fetch_trees import crown_radius, place_crowns

    rng = np.random.default_rng(1)
    grove = box(0, 0, 40, 30)
    crowns = place_crowns(grove, 12.0, rng)
    assert 15 < len(crowns) < 60
    assert all(grove.contains(Point(x, y)) for x, y, _ in crowns)
    assert all(0.8 * crown_radius(12.0) <= r <= 1.21 * crown_radius(12.0) for _, _, r in crowns)
    # A shrub-sized outline: still one tree, and a small one.
    shrub = Point(100, 100).buffer(1.2)
    assert len(place_crowns(shrub, 3.0, rng)) == 1 and place_crowns(shrub, 3.0, rng)[0][2] <= 2.9
    assert crown_radius(5.0) < crown_radius(20.0) <= 5.6


def test_overrides_read_points_outlines_and_lists(tmp_path):
    from src.core.overrides import load_overrides

    path = tmp_path / "overrides.json"
    path.write_text(json.dumps({
        "exclude": [{"osm_id": "node/1"}],
        "include": [{"osm_id": "way/2"}],
        "terrace_points": [{"id": "a", "lat": 60.1, "lon": 24.9}],
        "terrace_outlines": [{"id": "b", "outline": [[60.1, 24.9], [60.1, 24.91], [60.11, 24.9]]},
                             {"id": "c", "outline": [[60.1, 24.9], [60.1, 24.91], [60.11, 24.9]], "under_trees": True}],
        "hours": [{"osm_id": "node/3", "hours": "Mo-Su 12:00-23:00", "source": "https://example.org", "checked": "2026-12-11"}],
        "names": [{"osm_id": "node/4", "name": "New Place", "was": "Old Place"}],
        "addresses": [{"osm_id": "node/5", "address": "Malminkatu 22, 00100 Helsinki", "source": "https://example.org"}],
    }))
    overrides = load_overrides(path)
    assert overrides.excluded_osm_ids == {"node/1"} and overrides.included_osm_ids == {"way/2"}
    assert overrides.terrace_points == {"a": (24.9, 60.1)}
    corners = [(24.9, 60.1), (24.91, 60.1), (24.9, 60.11)]  # (lon, lat)
    assert overrides.terrace_outlines == {"b": corners, "c": corners}
    assert overrides.under_trees == {"c"}
    assert overrides.hours == {"node/3": "Mo-Su 12:00-23:00"}
    assert overrides.names == {"node/4": "New Place"}
    assert overrides.addresses == {"node/5": "Malminkatu 22, 00100 Helsinki"}


def test_hours_set_by_hand_replace_the_osm_tag():
    payload = {"elements": [
        node(1, "Placeholder hours", 60.168, 24.94, opening_hours="24/7"),
        node(2, "No hours", 60.17, 24.94),
        node(3, "Left alone", 60.172, 24.94, opening_hours="Mo-Su 10:00-20:00"),
    ]}
    by_hand = {"node/1": "Mo-Th 09:00-22:00; Fr-Su 10:00-24:00", "node/2": "Tu-Sa 17:00-23:00"}
    out, report = fv.build(EMPTY, payload, AREA, hours=by_hand)
    rows = {f["properties"]["osm_id"]: f["properties"] for f in out["features"]}
    assert rows["node/1"]["hours_text"] == by_hand["node/1"]
    assert json.loads(rows["node/1"]["hours_json"])["Fri"] == [600, 1440]
    assert json.loads(rows["node/2"]["hours_json"]) == {
        "Mon": None, "Tue": [1020, 1380], "Wed": [1020, 1380], "Thu": [1020, 1380], "Fri": [1020, 1380],
        "Sat": [1020, 1380], "Sun": None,
    }
    assert rows["node/3"]["hours_text"] == "Mo-Su 10:00-20:00"
    assert report["hours_by_hand"] == by_hand


def test_addresses_set_by_hand_replace_the_osm_tags():
    payload = {"elements": [
        node(1, "No address", 60.168, 24.94),
        node(2, "Wrong address", 60.17, 24.94, **{"addr:street": "Väärä katu", "addr:housenumber": "1"}),
        node(3, "Left alone", 60.172, 24.94, **{"addr:street": "Oikea katu", "addr:housenumber": "2"}),
    ]}
    by_hand = {"node/1": "Malminkatu 22, 00100 Helsinki", "node/2": "Fredrikinkatu 5, 00120 Helsinki"}
    out, _ = fv.build(EMPTY, payload, AREA, addresses=by_hand)
    rows = {f["properties"]["osm_id"]: f["properties"] for f in out["features"]}
    assert rows["node/1"]["address"] == "Malminkatu 22, 00100 Helsinki"
    assert rows["node/2"]["address"] == "Fredrikinkatu 5, 00120 Helsinki"
    assert rows["node/3"]["address"] == "Oikea katu 2"


def test_a_venue_renamed_by_hand_gets_the_new_name_and_a_new_id():
    payload = {"elements": [node(1, "Old Place", 60.168, 24.94), node(2, "Left alone", 60.17, 24.94)]}
    first, _ = fv.build(EMPTY, payload, AREA)
    assert {f["properties"]["id"] for f in first["features"]} == {"old_place", "left_alone"}

    names = {"node/1": "New Place"}
    out, report = fv.build(first, payload, AREA, names=names)
    rows = {f["properties"]["osm_id"]: f["properties"] for f in out["features"]}
    assert (rows["node/1"]["name"], rows["node/1"]["id"]) == ("New Place", "new_place")
    assert (rows["node/2"]["name"], rows["node/2"]["id"]) == ("Left alone", "left_alone")
    assert report["renamed"] == {"node/1": "Old Place"}

    # The new id stays on later runs, also once OSM has the new name and a longer one.
    again, _ = fv.build(out, payload, AREA, names=names)
    assert {f["properties"]["id"] for f in again["features"]} == {"new_place", "left_alone"}
    caught_up = {"elements": [node(1, "New Place", 60.168, 24.94), node(2, "Left alone", 60.17, 24.94)]}
    later, report = fv.build(again, caught_up, AREA, names=names)
    assert {f["properties"]["id"] for f in later["features"]} == {"new_place", "left_alone"}
    assert report["renamed"] == {}


def test_a_stale_mirror_is_passed_over(monkeypatch):
    import datetime as dt

    now = dt.datetime.now(dt.timezone.utc)
    answers = {
        fv.OVERPASS_ENDPOINTS[0]: {"osm3s": {"timestamp_osm_base": (now - dt.timedelta(days=90)).strftime("%Y-%m-%dT%H:%M:%SZ")}, "elements": [{"id": 1}]},
        fv.OVERPASS_ENDPOINTS[1]: {"osm3s": {"timestamp_osm_base": (now - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")}, "elements": [{"id": 1}, {"id": 2}]},
    }

    class Reply:
        def __init__(self, payload): self.payload = payload
        def raise_for_status(self): pass
        def json(self): return self.payload

    class Client:
        def __init__(self, **_): pass
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def post(self, endpoint, data): return Reply(answers[endpoint])

    monkeypatch.setattr(fv.httpx, "Client", Client)
    assert len(fv.fetch_overpass("query")["elements"]) == 2  # the current mirror, not the first one
    # With only stale mirrors left, the newest of them is still better than nothing.
    answers[fv.OVERPASS_ENDPOINTS[1]] = answers[fv.OVERPASS_ENDPOINTS[0]]
    answers[fv.OVERPASS_ENDPOINTS[2]] = {"osm3s": {"timestamp_osm_base": (now - dt.timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")}, "elements": [{"id": 1}, {"id": 2}, {"id": 3}]}
    assert len(fv.fetch_overpass("query")["elements"]) == 3


# --- railway tracks for the map ---------------------------------------------------------------

from src.preprocessing import fetch_map_base as fmb  # noqa: E402


def _track(kind, lon, south, north, **tags):
    return {
        "type": "way",
        "tags": {"railway": kind, **tags},
        "geometry": [{"lat": south, "lon": lon}, {"lat": north, "lon": lon}],
    }


def test_rails_keep_railways_in_the_open():
    payload = {
        "elements": [
            _track("rail", 24.94000, 60.170, 60.180),  # the main line, about 1.1 km
            _track("rail", 24.94007, 60.172, 60.1725, service="siding"),  # 55 m, four metres beside it
            _track("rail", 24.95000, 60.170, 60.180, tunnel="yes"),
            _track("tram", 24.96000, 60.170, 60.180),
            _track("rail", 24.97000, 60.170, 60.1705),  # 55 m on its own: a slipway
            _track("subway", 24.98000, 60.170, 60.180, tunnel="no"),
        ]
    }
    # The area stops halfway up, so every line is cut there.
    area = gpd.GeoSeries([box(24.93, 60.16, 24.99, 60.175)], crs="EPSG:4326").to_crs(fmb.CRS).iloc[0]
    rails = fmb.build_rails(payload, area)

    lons = sorted(round(x, 3) for x in rails.geometry.centroid.to_crs("EPSG:4326").x)
    assert lons == [24.94, 24.94, 24.98]
    assert sorted(round(length, -1) for length in rails.length) == pytest.approx([60, 560, 560], abs=10)
    assert rails.geometry.within(area.buffer(1)).all()


def test_rails_query_asks_for_trains_and_metro_inside_the_map():
    bounds = gpd.GeoSeries([box(24.93, 60.16, 24.99, 60.175)], crs="EPSG:4326").to_crs(fmb.CRS).total_bounds
    query = fmb.rails_query(tuple(bounds))
    assert '["railway"~"^(rail|subway)$"]' in query
    south, west, north, east = (float(v) for v in query.split("](")[1].split(")")[0].split(","))
    assert south < 60.16 + 1e-3 < 60.175 - 1e-3 < north and west < 24.93 + 1e-3 < 24.99 - 1e-3 < east
