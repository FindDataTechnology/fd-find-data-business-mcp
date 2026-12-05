"""city_wage_read must pass domain failures through verbatim.

Change: fix-city-wage-read-domain-errors. The old implementation treated any
dict from ``domain_query`` (including ``domain_unavailable``) as "not found",
mislabelling a data-machine outage as ``unknown_province`` /
``no_clean_city_wage`` / ``no_rows`` — callers then retried province spellings
instead of reporting the outage.
"""
from __future__ import annotations

from fd_find_data_business_mcp import domain, server

_FAIL = {"status": "domain_unavailable", "detail": "OperationalError"}

_PROV = [{"code": "sx"}]
_CAND = [{"id": 1, "name": "各市平均工资"}]
_ROWS = [{"region": "太原", "value": 100.0, "unit": "元"}]


def _fake_query(prov=("ok", _PROV), cand=("ok", _CAND), rows=("ok", _ROWS)):
    """Route by SQL shape: province dict, strict candidate (GROUP BY), rows."""
    def q(dbname, sql, params=None):
        if "yb_province_dict" in sql:
            return _PROV if prov[0] == "ok" else prov[1]
        if "GROUP BY" in sql:
            return _CAND if cand[0] == "ok" else cand[1]
        return _ROWS if rows[0] == "ok" else rows[1]
    return q


def test_province_lookup_failure_passes_through(monkeypatch):
    monkeypatch.setattr(domain, "query", _fake_query(prov=("err", _FAIL)))
    out = server.city_wage_read("山西", 2023)
    assert out == _FAIL
    assert "unknown_province" not in out


def test_candidate_failure_passes_through_without_fallback(monkeypatch):
    import fd_find_data_business_mcp.yearbook_wage as yw

    mined = {"called": 0}

    def _mine(*a, **k):
        mined["called"] += 1
        return None

    monkeypatch.setattr(yw, "mine_city_wage", _mine)
    monkeypatch.setattr(domain, "query", _fake_query(cand=("err", _FAIL)))
    out = server.city_wage_read("山西", 2023)
    assert out == _FAIL
    assert mined["called"] == 0


def test_rows_failure_passes_through(monkeypatch):
    monkeypatch.setattr(domain, "query", _fake_query(rows=("err", _FAIL)))
    out = server.city_wage_read("山西", 2023)
    assert out == _FAIL
    assert "no_rows" not in out


def test_clean_result_unchanged(monkeypatch):
    monkeypatch.setattr(domain, "query", _fake_query())
    out = server.city_wage_read("山西", 2023)
    assert out["count"] == 1
    assert out["results"][0] == {"region": "太原", "value": 100.0,
                                 "unit": "元", "brand": "finddata"}
