"""Read-surface guards: silent truncation, optional windows, degraded ranges.

Three defects surfaced in the 2026-12-04 read-surface audit:

1. ``read`` / ``province_wage_read`` silently truncated over-limit lists.
2. ``indicator_series_read`` passed ``None`` windows downstream (TypeError) and
   let non-``SeriesRouteError`` exceptions break the whole batch.
3. ``read_range`` returned ``{cid: []}`` for both "source failed" and "truly
   empty", making an unreachable source look like no data.

Every test here is a negative case that is red on the pre-fix implementation.
The fakes sit at the real import sites (``fd_open_data_mcp.core`` and
``fd_open_data_mcp.fetch.dispatch``) because the server imports them inside
each tool body.
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("FDBIZ_JWKS_URI", "")  # no auth in unit tests

import fd_find_data_business_mcp.server as biz  # noqa: E402
import fd_find_data_business_mcp.series_router as sr  # noqa: E402
import fd_open_data_mcp.core as core  # noqa: E402
import fd_open_data_mcp.db as odb  # noqa: E402
import fd_open_data_mcp.fetch.dispatch as dispatch_mod  # noqa: E402
from fd_open_data_mcp.models import Concept, Entity  # noqa: E402


class _FakeSession:
    def close(self):
        pass


@pytest.fixture
def fake_session(monkeypatch):
    monkeypatch.setattr(biz, "_session", lambda: _FakeSession())


# --- 1. over-limit lists are refused, never silently truncated -----------------


def test_read_refuses_more_than_366_dates(fake_session, monkeypatch):
    monkeypatch.setattr(core, "read_cache", lambda *a: None)
    dates = [f"2024-{i:03d}" for i in range(400)]
    with pytest.raises(ValueError) as ei:
        biz.read(1, "city", 1, dates)
    msg = str(ei.value)
    assert "400" in msg and "366" in msg
    assert "truncated" in msg  # explicit refusal, not a silent cut


def test_read_at_limit_still_serves_all(fake_session, monkeypatch):
    monkeypatch.setattr(core, "read_cache", lambda *a: None)
    dates = [f"2024-{i:03d}" for i in range(366)]
    out = biz.read(1, "city", 1, dates)
    assert len(out) == 366


class _ProvinceDB:
    """Concept + Entity session stand-in for province_wage_read."""

    def __init__(self):
        self.concept = Concept(id=7, code="wage.average.urban_unit",
                               entity_type="province", frequency="yearly")
        self.entity = Entity(id=3, name_zh="北京市", entity_type="province")

    def get_session(self):
        db = self

        class Q:
            def __init__(self, val):
                self.val = val

            def filter_by(self, *a, **k):
                return self

            def filter(self, *a, **k):
                return self

            def first(self):
                return self.val

        class S(_FakeSession):
            def query(self, model, *a):
                return Q(db.concept if model is Concept else db.entity)

        return S()


def test_province_wage_refuses_more_than_20_years(monkeypatch):
    monkeypatch.setattr(biz, "_session", lambda: _ProvinceDB().get_session())
    monkeypatch.setattr(core, "read_cache", lambda *a: None)
    with pytest.raises(ValueError) as ei:
        biz.province_wage_read("北京市", [str(2000 + i) for i in range(25)])
    msg = str(ei.value)
    assert "25" in msg and "20" in msg and "truncated" in msg


def test_province_wage_within_limit_unchanged(monkeypatch):
    monkeypatch.setattr(biz, "_session", lambda: _ProvinceDB().get_session())
    monkeypatch.setattr(core, "read_cache", lambda *a: None)
    out = biz.province_wage_read("北京市", [str(2000 + i) for i in range(20)])
    assert len(out) == 20 and out[0]["status"] == "unavailable"


# --- 2. optional series window is normalized; batch is isolated ----------------

_ROW = {"indicator_id": "fd_open_data:gdp", "date": "2020-12-31",
        "value": 1.0, "unit": "u", "brand": "finddata"}


class _ConceptDB:
    def get_session(self):
        concept = Concept(id=7, code="gdp", entity_type="country",
                          frequency="daily")

        class Q:
            def filter(self, *a):
                return self

            def first(self):
                return concept

        class S(_FakeSession):
            def query(self, *a):
                return Q()

        return S()


def test_downstream_really_rejects_none_window():
    """Proof the dependency cannot take None: ``None > None`` TypeError."""
    with pytest.raises(TypeError):
        dispatch_mod.read_range(None, [1], "country", 1, None, None)


def test_missing_window_is_normalized_not_typeerror(monkeypatch):
    monkeypatch.setattr(odb, "get_database", lambda: _ConceptDB())
    monkeypatch.setattr(core, "read_cache_range", lambda *a: [])
    calls = {}

    def fake_dispatch(session, cids, et, eid, start, end):
        calls["window"] = (start, end)
        assert isinstance(start, str) and isinstance(end, str)
        return {cid: [_ROW] for cid in cids}

    monkeypatch.setattr(core, "dispatch_read_range", fake_dispatch)
    out = biz.indicator_series_read(["fd_open_data:gdp"], "country", 1)
    assert out["errors"] == []
    assert [r["indicator_id"] for r in out["results"]] == ["fd_open_data:gdp"]
    assert calls["window"] == ("0000-01-01", "9999-12-31")


def test_reversed_window_is_structured_error_not_typeerror(monkeypatch):
    monkeypatch.setattr(odb, "get_database", lambda: _ConceptDB())
    monkeypatch.setattr(core, "read_cache_range", lambda *a: [])
    out = biz.indicator_series_read(
        ["fd_open_data:gdp"], "country", 1, start="2024", end="2020")
    assert out["results"] == [] and out["rows_returned"] == 0
    assert out["errors"][0]["indicator_id"] == "fd_open_data:gdp"
    assert "start" in out["errors"][0]["error"]


def test_unexpected_exception_is_batch_isolated(monkeypatch):
    def fake_read_series(iid, et, eid, start, end):
        if iid == "bad":
            raise TypeError("boom")
        return [dict(_ROW, indicator_id=iid)]

    monkeypatch.setattr(sr, "read_series", fake_read_series)
    out = biz.indicator_series_read(["bad", "good"], "country", 1,
                                    start="2020", end="2020")
    assert [r["indicator_id"] for r in out["results"]] == ["good"]
    assert out["errors"][0]["indicator_id"] == "bad"
    assert "TypeError" in out["errors"][0]["error"]


# --- 3. degraded/empty cold ranges are distinguishable from empty lists --------


class _RangeRow:
    def __init__(self, date, value, unit):
        self.date, self.value, self.unit = date, value, unit


def _coverage(concept_id, *, values=(), degraded=False, failed=(),
              reason=None):
    return {concept_id: {
        "values": list(values),
        "coverage": {"requested": ["2020-01-01", "2020-12-31"],
                     "covered": [], "missing": [], "known_empty": [],
                     "complete": not values},
        "degraded": {"degraded": degraded, "reason": reason,
                     "sources_failed": list(failed)},
        "served_from": "none",
    }}


def test_source_failure_is_degraded_not_empty(fake_session, monkeypatch):
    monkeypatch.setattr(core, "read_cache_range", lambda *a: [])
    monkeypatch.setattr(
        dispatch_mod, "read_range_with_coverage",
        lambda s, cids, et, eid, start, end: _coverage(
            cids[0], degraded=True, failed=["eastmoney"],
            reason="all sources failed (eastmoney)"))
    # The old path (plain dispatch) would have produced {7: []} silently.
    monkeypatch.setattr(core, "dispatch_read_range", lambda *a: {7: []})
    out = biz.read_range([7], "country", 1, "2020-01-01", "2020-12-31")
    assert out[7] == []
    assert out["degraded"][7]["degraded"] is True
    assert out["degraded"][7]["sources_failed"] == ["eastmoney"]
    assert "empty" not in out


def test_truthful_empty_is_marked_no_observation(fake_session, monkeypatch):
    monkeypatch.setattr(core, "read_cache_range", lambda *a: [])
    monkeypatch.setattr(
        dispatch_mod, "read_range_with_coverage",
        lambda s, cids, et, eid, start, end: _coverage(cids[0]))
    monkeypatch.setattr(core, "dispatch_read_range", lambda *a: {7: []})
    out = biz.read_range([7], "country", 1, "2020-01-01", "2020-12-31")
    assert out[7] == []
    assert out["empty"][7] == "no_observation"
    assert "degraded" not in out


def test_successful_cold_fetch_is_unchanged(fake_session, monkeypatch):
    monkeypatch.setattr(core, "read_cache_range", lambda *a: [])
    monkeypatch.setattr(
        dispatch_mod, "read_range_with_coverage",
        lambda s, cids, et, eid, start, end: _coverage(
            cids[0], values=[{"date": "2020-06-30", "value": "9.5",
                              "unit": "万人"}]))
    out = biz.read_range([7], "country", 1, "2020-01-01", "2020-12-31")
    assert out == {7: [{"date": "2020-06-30", "value": 9.5,
                        "unit": "万人", "brand": "finddata"}]}


def test_cached_range_skips_coverage_call(fake_session, monkeypatch):
    monkeypatch.setattr(core, "read_cache_range",
                        lambda *a: [_RangeRow("2020-01-01", "1", "万人")])

    def boom(*a):
        raise AssertionError("coverage reader must not run on a cache hit")

    monkeypatch.setattr(dispatch_mod, "read_range_with_coverage", boom)
    out = biz.read_range([7], "country", 1, "2020-01-01", "2020-12-31")
    assert out == {7: [{"date": "2020-01-01", "value": 1.0,
                        "unit": "万人", "brand": "finddata"}]}


def test_annotations_do_not_inflate_rows_returned():
    structured = {"7": [{"a": 1}, {"a": 2}], "8": [],
                  "empty": {"8": "no_observation"},
                  "degraded": {"9": {"degraded": True}}}
    assert biz._count_read_rows("read_range", structured) == 2
