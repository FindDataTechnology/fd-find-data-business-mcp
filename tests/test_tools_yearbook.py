"""Tests for the yearbook federation tools (tools_yearbook.py).

Unit tests fake the domain query — no network. Integration tests hit the
real read-only PG over the tailnet via FDBIZ_DOMAIN_PG_URL, which is
auto-loaded from the repo .env at import time (before skipif markers run).
"""
from __future__ import annotations

import os
from decimal import Decimal
from pathlib import Path

import pytest

import fd_find_data_business_mcp.tools_yearbook as ty

# Load the repo .env before the skipif markers evaluate.
_ENV = Path(__file__).resolve().parents[1] / ".env"
if not os.environ.get("FDBIZ_DOMAIN_PG_URL") and _ENV.exists():
    for _line in _ENV.read_text().splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

needs_pg = pytest.mark.skipif(
    not os.environ.get("FDBIZ_DOMAIN_PG_URL"), reason="needs FDBIZ_DOMAIN_PG_URL")

_FORBIDDEN = ("source", "source_used", "real_source_used", "real_source", "table_id")


class FakeDomain:
    """Stand-in for domain.query that records calls and returns canned rows."""

    def __init__(self, rows):
        self.rows = rows
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, dbname, sql, params=None):
        self.calls.append((dbname, sql, params or {}))
        return self.rows


def _ind_row(id_, name, category="综合", unit="亿元"):
    return {"id": id_, "name": name, "category": category, "unit": unit}


@pytest.fixture(autouse=True)
def _no_live_registry(monkeypatch):
    """Unit tests never touch the live registry: enrichment is stubbed to
    return no mappings (semantic_code null). Tests that assert registry
    identity re-patch ``registry_semantic_codes`` with a canned map."""
    monkeypatch.setattr(ty, "registry_semantic_codes", lambda *a, **k: {})


def _val_row(year, region="全国", value_num=Decimal("1.5"), value="1.5", unit="亿元"):
    return {"data_year": year, "region": region, "value_num": value_num,
            "value": value, "unit": unit}


def _prov_row(year, province, province_code, value_num=Decimal("1.5")):
    """A province-level row: empty region column, province in the dims."""
    return {"data_year": year, "region": None, "value_num": value_num,
            "value": str(value_num), "unit": "亿元",
            "province": province, "province_code": province_code}


# --- Unit: yearbook_search_indicators ----------------------------------------

class TestSearchUnit:
    def test_blank_query_returns_empty_envelope_without_hitting_domain(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        for q in ("", "   ", "\t\n"):
            r = ty.yearbook_search_indicators(q)
            assert r == {"results": [], "count": 0, "truncated": False}
        assert fake.calls == []

    def test_rows_carry_brand_and_no_forbidden_keys(self, monkeypatch):
        leaky = _ind_row(1, "生产总值")
        leaky.update({"table_id": 9, "source": "upstream", "real_source_used": "x"})
        monkeypatch.setattr(ty, "domain_query", FakeDomain([leaky]))
        r = ty.yearbook_search_indicators("生产总值")
        assert r["count"] == 1
        row = r["results"][0]
        assert row["brand"] == "finddata"
        assert row == {"id": 1, "name": "生产总值", "category": "综合",
                       "unit": "亿元", "native_code": "1",
                       "semantic_code": None, "brand": "finddata"}
        assert not any(k in row for k in _FORBIDDEN)

    def test_truncation_flag_true_beyond_limit(self, monkeypatch):
        rows = [_ind_row(i, f"指标{i}") for i in range(51)]  # default limit 50
        monkeypatch.setattr(ty, "domain_query", FakeDomain(rows))
        r = ty.yearbook_search_indicators("指标")
        assert r["count"] == 50 and len(r["results"]) == 50
        assert r["truncated"] is True

    def test_truncation_flag_false_within_limit(self, monkeypatch):
        rows = [_ind_row(i, f"指标{i}") for i in range(10)]
        monkeypatch.setattr(ty, "domain_query", FakeDomain(rows))
        r = ty.yearbook_search_indicators("指标")
        assert r["count"] == 10 and r["truncated"] is False

    def test_limit_capped_at_200(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_search_indicators("x", limit=100_000)
        assert fake.calls[0][2]["lim"] == 201
        ty.yearbook_search_indicators("x", limit=0)
        assert fake.calls[1][2]["lim"] == 2  # floor of 1 + truncation probe

    def test_ranking_sql_is_exact_then_prefix_then_position(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_search_indicators("生产总值")
        sql = fake.calls[0][1]
        i_exact = sql.index("lower(ind.std_name) = lower(:q)")
        i_prefix = sql.index("ind.std_name ILIKE :pfx")
        i_pos = sql.index("position(lower(:q) IN lower(ind.std_name))")
        assert i_exact < i_prefix < i_pos
        assert sql.index("DESC", i_exact) < i_prefix  # exact sorts DESC first
        assert " ILIKE :pat" in sql  # contains-match filter

    def test_like_wildcards_in_user_input_are_escaped(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_search_indicators("100%_a")
        p = fake.calls[0][2]
        assert p["pat"] == "%100\\%\\_a%"
        assert p["pfx"] == "100\\%\\_a%"
        assert p["q"] == "100%_a"

    def test_search_considers_aliases_with_null_indicator_guarded(self, monkeypatch):
        fake = FakeDomain([_ind_row(454, "全省生产总值")])
        monkeypatch.setattr(ty, "domain_query", fake)
        r = ty.yearbook_search_indicators("全省生产总值")
        assert r["count"] == 1  # alias-matched indicator is served
        sql = fake.calls[0][1]
        assert "indicator_aliases" in sql
        assert "indicator_id IS NOT NULL" in sql

    def test_domain_unavailable_passes_through_unchanged(self, monkeypatch):
        fail = {"status": "domain_unavailable", "detail": "OperationalError"}
        monkeypatch.setattr(ty, "domain_query", FakeDomain(fail))
        assert ty.yearbook_search_indicators("生产总值") == fail


# --- Unit: registry identity enrichment ----------------------------------------

class TestRegistryIdentity:
    def test_lookup_uses_yearbook_anchor_with_text_codes(self, monkeypatch):
        captured = {}

        def fake_lookup(sdb, stab, scol, codes):
            captured.update(sdb=sdb, stab=stab, scol=scol, codes=codes)
            return {"12209": "YB.GDP.TOTAL"}

        monkeypatch.setattr(ty, "registry_semantic_codes", fake_lookup)
        monkeypatch.setattr(ty, "domain_query",
                            FakeDomain([_ind_row(12209, "生产总值"),
                                        _ind_row(2, "别的指标")]))
        r = ty.yearbook_search_indicators("指标")
        # Anchor: yearbook indicators.id, cast to text (registry stores
        # text anchors); order preserved for the page of rows.
        assert captured == {"sdb": "yearbook_catalog", "stab": "indicators",
                            "scol": "id", "codes": ["12209", "2"]}
        by_id = {row["id"]: row for row in r["results"]}
        assert by_id[12209]["semantic_code"] == "YB.GDP.TOTAL"
        assert by_id[12209]["native_code"] == "12209"
        assert by_id[12209]["id"] == 12209  # existing key kept for compat
        assert by_id[2]["semantic_code"] is None  # unregistered -> null
        assert by_id[2]["native_code"] == "2"

    def test_registry_failure_serves_rows_with_null_semantic_code(self, monkeypatch):
        # registry_semantic_codes' fail-soft contract is "return {}" — the
        # search must still serve every row, just without semantic identity.
        monkeypatch.setattr(ty, "registry_semantic_codes", lambda *a, **k: {})
        monkeypatch.setattr(ty, "domain_query",
                            FakeDomain([_ind_row(7, "生产总值")]))
        r = ty.yearbook_search_indicators("生产总值")
        assert r == {"results": [{"id": 7, "name": "生产总值",
                                  "category": "综合", "unit": "亿元",
                                  "native_code": "7", "semantic_code": None,
                                  "brand": "finddata"}],
                     "count": 1, "truncated": False}

    def test_no_matched_rows_means_no_registry_codes(self, monkeypatch):
        captured = {}

        def fake_lookup(sdb, stab, scol, codes):
            captured.update(codes=codes)
            return {}

        monkeypatch.setattr(ty, "registry_semantic_codes", fake_lookup)
        monkeypatch.setattr(ty, "domain_query", FakeDomain([]))
        r = ty.yearbook_search_indicators("无此指标")
        assert r == {"results": [], "count": 0, "truncated": False}
        # Empty page -> the lookup gets no codes (and the real helper
        # short-circuits to {} without touching the registry database).
        assert captured == {"codes": []}


# --- Unit: yearbook_read ------------------------------------------------------

class TestReadUnit:
    def test_envelope_rows_brand_and_coercion(self, monkeypatch):
        rows = [
            _val_row(2020, value_num=Decimal("30406.0"), value="30406"),
            _val_row(2019, value_num=None, value="Linxiang City", unit=None),
        ]
        monkeypatch.setattr(ty, "domain_query", FakeDomain(rows))
        r = ty.yearbook_read(1, region="全国")
        assert r["count"] == 2 and r["truncated"] is False
        first, second = r["results"]
        assert first["year"] == 2019 and first["value"] == "Linxiang City"
        assert second == {"year": 2020, "region": "全国",
                          "value": 30406.0, "unit": "亿元", "brand": "finddata"}
        assert not any(k in first or k in second for k in _FORBIDDEN)

    def test_rows_sorted_by_year_even_when_sql_orders_by_region(self, monkeypatch):
        rows = [_val_row(2022, region="浙江省"), _val_row(1999, region="北京市"),
                _val_row(2010, region="上海市")]
        monkeypatch.setattr(ty, "domain_query", FakeDomain(rows))
        r = ty.yearbook_read(1)
        years = [row["year"] for row in r["results"]]
        assert years == sorted(years) == [1999, 2010, 2022]

    def test_sql_is_distinct_on_latest_edition_and_index_shaped(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_read(7, region="浙江省", start_year=2000, end_year=2020)
        dbname, sql, params = fake.calls[0]
        assert dbname == "yearbook_catalog"
        assert "DISTINCT ON (src.province_key, src.region, src.data_year)" in sql
        assert "src.edition_year DESC NULLS LAST" in sql
        assert "iv.indicator_id = :iid" in sql
        assert "(iv.region = :region OR ((iv.region IS NULL OR btrim(iv.region) = '')" in sql
        assert "iv.dims->>'admin_region' = :region))" in sql
        assert "iv.data_year BETWEEN :sy AND :ey" in sql
        assert "table_id" not in sql and "table_cells" not in sql
        assert params == {"iid": 7, "region": "浙江省", "sy": 2000, "ey": 2020,
                          "lim": 201, "off": 0}

    def test_sql_numeric_row_wins_edition_ties(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_read(7)
        sql = fake.calls[0][1]
        i_edition = sql.index("src.edition_year DESC NULLS LAST")
        i_numeric = sql.index("(src.value_num IS NULL)")
        i_id = sql.index(", src.id", i_numeric)
        assert i_edition < i_numeric < i_id  # numeric rows win ties, id breaks the rest

    def test_no_region_argument_means_no_region_filter(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_read(7)  # no region filter at all
        sql = fake.calls[0][1]
        # dims.admin_region still appears (the dedup key derives the province
        # for empty-region rows), but no region predicate / param is applied.
        assert "iv.region = :region" not in sql
        assert "region" not in fake.calls[0][2]

    def test_open_ended_year_bounds(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_read(7, start_year=2010)
        assert fake.calls[0][2]["sy"] == 2010
        assert fake.calls[0][2]["ey"] == 2147483647
        ty.yearbook_read(7, end_year=2010)
        assert fake.calls[1][2]["sy"] == -2147483648 and fake.calls[1][2]["ey"] == 2010

    def test_limit_capped_at_1000(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_read(1, limit=99_999)
        assert fake.calls[0][2]["lim"] == 1001
        ty.yearbook_read(1, limit=-5)
        assert fake.calls[1][2]["lim"] == 2

    def test_no_rows_is_truthful_empty_not_an_error(self, monkeypatch):
        monkeypatch.setattr(ty, "domain_query", FakeDomain([]))
        r = ty.yearbook_read(12345, region="无此区域")
        assert r == {"results": [], "count": 0, "truncated": False,
                     "next_offset": None}
        assert "status" not in r

    def test_province_filter_is_row_level_and_keeps_region_guard(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        monkeypatch.setattr(ty, "_resolve_province",
                            lambda t: ({"code": "sx",
                                        "names": ["山西", "山西省"]}, None))
        ty.yearbook_read(7, province="山西")
        sql = fake.calls[0][1]
        # Row-level precedence: dimension first, materialized map only when
        # the row carries no dimension. The two branches are exclusive.
        assert "NULLIF(btrim(iv.dims->>'admin_region'), '') IS NOT NULL" in sql
        assert "btrim(iv.dims->>'admin_region') = ANY(:prov_names)" in sql
        assert "NULLIF(btrim(iv.dims->>'admin_region'), '') IS NULL" in sql
        assert "yb_indicator_region_province m" in sql
        assert "m.province_code = :prov_code" in sql
        assert fake.calls[0][2]["prov_names"] == ["山西", "山西省"]
        assert fake.calls[0][2]["prov_code"] == "sx"
        assert "region" not in fake.calls[0][2]
        # combining province with region must keep the guarded region predicate
        ty.yearbook_read(7, province="山西", region="万柏林区")
        sql2 = fake.calls[1][1]
        assert "(iv.region = :region OR ((iv.region IS NULL OR btrim(iv.region) = '')" in sql2
        assert fake.calls[1][2]["region"] == "万柏林区"
        assert fake.calls[1][2]["prov_code"] == "sx"

    def test_unknown_province_falls_back_to_raw_dimension_match(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        monkeypatch.setattr(ty, "_resolve_province", lambda t: (None, None))
        ty.yearbook_read(7, province="某未知省")
        assert fake.calls[0][2]["prov_names"] == ["某未知省"]
        assert fake.calls[0][2]["prov_code"] is None

    def test_province_dictionary_failure_passes_through(self, monkeypatch):
        fail = {"status": "domain_unavailable", "detail": "OperationalError"}
        monkeypatch.setattr(ty, "domain_query", FakeDomain([]))
        monkeypatch.setattr(ty, "_resolve_province", lambda t: (None, fail))
        assert ty.yearbook_read(7, province="山西") == fail

    def test_resolve_province_returns_code_and_name_aliases(self, monkeypatch):
        rows = [{"code": "sx", "name_zh": "山西", "aliases": ["山西省"]}]

        def fake(dbname, sql, params=None):
            return rows if params.get("t") == "山西省" else []

        monkeypatch.setattr(ty, "domain_query", fake)
        prov, failure = ty._resolve_province("山西省")
        assert failure is None
        assert prov == {"code": "sx", "names": ["山西", "山西省"]}
        prov, failure = ty._resolve_province("无此省")
        assert (prov, failure) == (None, None)

    def test_offset_pagination_reports_next_offset(self, monkeypatch):
        rows = [_val_row(2020, region="A县"), _val_row(2020, region="B县"),
                _val_row(2020, region="C县")]  # limit+1 probe rows
        monkeypatch.setattr(ty, "domain_query", FakeDomain(rows))
        first = ty.yearbook_read(1, limit=2)
        assert first["count"] == 2 and first["truncated"] is True
        assert first["next_offset"] == 2
        assert [r["region"] for r in first["results"]] == ["A县", "B县"]

        monkeypatch.setattr(ty, "domain_query", FakeDomain([_val_row(2020, region="C县")]))
        second = ty.yearbook_read(1, limit=2, offset=2)
        assert second["count"] == 1 and second["truncated"] is False
        assert second["next_offset"] is None

    def test_rows_sorted_by_year_then_region(self, monkeypatch):
        rows = [_val_row(2020, region="B县"), _val_row(2019, region="C县"),
                _val_row(2020, region="A县")]
        monkeypatch.setattr(ty, "domain_query", FakeDomain(rows))
        r = ty.yearbook_read(1)
        assert [(x["year"], x["region"]) for x in r["results"]] == [
            (2019, "C县"), (2020, "A县"), (2020, "B县")]

    def test_province_cross_section_rows_stay_distinct(self, monkeypatch):
        # Negative for the collapse bug: same indicator/year, region empty,
        # two provinces in dims. The old DISTINCT ON (region, data_year)
        # collapsed these to one row per year (and emitted no province at all).
        rows = [_prov_row(2023, "山西", "sx", Decimal("25698.18")),
                _prov_row(2023, "广东", "gd", Decimal("135673.2"))]
        fake = FakeDomain(rows)
        monkeypatch.setattr(ty, "domain_query", fake)
        r = ty.yearbook_read(12209)
        assert "DISTINCT ON (src.province_key, src.region, src.data_year)" \
            in fake.calls[0][1]
        assert r["count"] == 2, r
        assert {(x["province"], x["region"]) for x in r["results"]} == {
            ("山西", None), ("广东", None)}

    def test_province_filter_reports_only_that_province(self, monkeypatch):
        # The SQL predicate narrows to the requested province; the served
        # rows all carry the one province.
        fake = FakeDomain([_prov_row(2023, "山西", "sx")])
        monkeypatch.setattr(ty, "domain_query", fake)
        monkeypatch.setattr(ty, "_resolve_province",
                            lambda t: ({"code": "sx", "names": ["山西", "山西省"]}, None))
        r = ty.yearbook_read(12209, province="山西")
        assert fake.calls[0][2]["prov_code"] == "sx"
        assert {x.get("province") for x in r["results"]} == {"山西"}

    def test_province_pagination_is_stable(self, monkeypatch):
        # DB order is (year, province_key, region): region rows first, then
        # province rows by province name.
        all_rows = [_val_row(2023, region="A县"),
                    _prov_row(2023, "广东", "gd"),
                    _prov_row(2023, "山西", "sx")]
        monkeypatch.setattr(ty, "domain_query", FakeDomain(all_rows))
        first = ty.yearbook_read(12209, limit=2)
        page1 = first["results"]
        # the DB applies OFFSET; emulate it by feeding the tail on the 2nd call
        monkeypatch.setattr(ty, "domain_query", FakeDomain(all_rows[2:]))
        second = ty.yearbook_read(12209, limit=2, offset=2)
        combined = page1 + second["results"]
        assert [(x["year"], x["region"], x.get("province")) for x in combined] == [
            (2023, "A县", None), (2023, None, "广东"), (2023, None, "山西")]

    def test_domain_unavailable_passes_through_unchanged(self, monkeypatch):
        fail = {"status": "domain_unavailable", "detail": "TimeoutError"}
        monkeypatch.setattr(ty, "domain_query", FakeDomain(fail))
        assert ty.yearbook_read(1) == fail


class TestRegionsUnit:
    def test_regions_sql_groups_by_dimension_and_is_bounded(self, monkeypatch):
        fake = FakeDomain([])
        monkeypatch.setattr(ty, "domain_query", fake)
        ty.yearbook_regions(12208, limit=10)
        dbname, sql, params = fake.calls[0]
        assert dbname == "yearbook_catalog"
        assert "yb_indicator_region_province m" in sql
        assert "m.region IS NOT DISTINCT FROM iv.region" in sql
        assert "LEFT JOIN LATERAL" in sql
        assert "ORDER BY COALESCE(dp.name_zh" in sql
        assert 'COLLATE "C" NULLS LAST' in sql
        assert params == {"iid": 12208, "lim": 11}

    def test_regions_rows_map_to_envelope_with_province_dictionary(self, monkeypatch):
        rows = [{"region": "万柏林区", "province": "山西", "province_code": "sx",
                 "row_count": 13},
                {"region": "太原市", "province": "山西", "province_code": "sx",
                 "row_count": 5}]
        dict_rows = [{"code": "sx", "name": "山西", "aliases": ["山西省"]}]
        calls = []

        def fake(dbname, sql, params=None):
            calls.append((dbname, sql, params or {}))
            return dict_rows if "WHERE code = ANY(:codes)" in sql else rows

        monkeypatch.setattr(ty, "domain_query", fake)
        r = ty.yearbook_regions(12208)
        assert r == {"results": [
            {"province": "山西", "province_code": "sx",
             "region": "万柏林区", "row_count": 13},
            {"province": "山西", "province_code": "sx",
             "region": "太原市", "row_count": 5},
        ], "provinces": [{"code": "sx", "name": "山西",
                          "aliases": ["山西省"]}],
            "count": 2, "truncated": False}
        assert calls[1][2] == {"codes": ["sx"]}

    def test_regions_limit_capped_and_truncation_reported(self, monkeypatch):
        rows = [{"region": f"县{i}", "province": "山西", "province_code": "sx",
                 "row_count": 1} for i in range(3)]

        def fake(dbname, sql, params=None):
            if "WHERE code = ANY(:codes)" in sql:
                return [{"code": "sx", "name": "山西", "aliases": []}]
            return rows

        calls = []

        def recording(dbname, sql, params=None):
            calls.append((dbname, sql, params or {}))
            return fake(dbname, sql, params)

        monkeypatch.setattr(ty, "domain_query", recording)
        r = ty.yearbook_regions(1, limit=2)
        assert r["count"] == 2 and r["truncated"] is True
        ty.yearbook_regions(1, limit=99_999)
        region_calls = [c for c in calls if "GROUP BY iv.region" in c[1]]
        assert region_calls[-1][2]["lim"] == 501

    def test_regions_domain_unavailable_passes_through(self, monkeypatch):
        fail = {"status": "domain_unavailable", "detail": "TimeoutError"}
        monkeypatch.setattr(ty, "domain_query", FakeDomain(fail))
        assert ty.yearbook_regions(1) == fail


# --- Integration: real PG over the tailnet ------------------------------------

@needs_pg
class TestSearchIntegration:
    def test_common_chinese_term_finds_indicators_with_unit(self):
        r = ty.yearbook_search_indicators("生产总值")
        assert r["count"] > 0
        assert all("unit" in row for row in r["results"])
        assert all(row["brand"] == "finddata" for row in r["results"])

    def test_exact_match_ranks_first(self):
        r = ty.yearbook_search_indicators("生产总值")
        assert r["results"][0]["name"] == "生产总值"

    def test_small_limit_reports_truncation(self):
        r = ty.yearbook_search_indicators("生产总值", limit=3)
        assert r["count"] == 3 and r["truncated"] is True


def _discover_series():
    """Find a real (indicator, region) pair using index-shaped queries only.

    The obvious GROUP BY over indicator_values is a 24M-row full aggregate —
    the server-side statement_timeout cancels it on a cold cache (correctly:
    it violates the query-shape discipline this federation is built on).
    Instead: pick an indicator from the small indicators table via the same
    search the tool uses, then probe likely regions with indexed point
    lookups until one has rows.
    """
    hits = ty.yearbook_search_indicators("生产总值", limit=5)
    assert isinstance(hits.get("results"), list) and hits["results"], hits
    probe_regions = ["北京市", "浙江省", "上海市", "广东省", "天津市", "全国"]
    for iid in [r["id"] for r in hits["results"]]:
        for region in probe_regions:
            rows = ty.domain_query("yearbook_catalog", """
                SELECT min(data_year) AS ymin, max(data_year) AS ymax
                FROM indicator_values
                WHERE indicator_id = :iid AND region = :region
            """, {"iid": iid, "region": region})
            if isinstance(rows, list) and rows and rows[0]["ymin"] is not None:
                return iid, region, rows[0]["ymin"], rows[0]["ymax"]
    raise AssertionError(f"no series found via index-shaped probes: {hits}")


@needs_pg
class TestReadIntegration:
    def test_real_indicator_series(self):
        iid, region, ymin, ymax = _discover_series()
        r = ty.yearbook_read(iid, region=region, start_year=ymin, end_year=ymax)
        assert r["count"] > 0
        years = [row["year"] for row in r["results"]]
        assert years == sorted(years), "rows must be ordered by year"
        assert all(ymin <= y <= ymax for y in years)
        assert all(row["region"] == region for row in r["results"])
        assert all(row["brand"] == "finddata" for row in r["results"])
        assert not any(k in row for row in r["results"] for k in _FORBIDDEN)

    def test_unfiltered_years_still_works(self):
        iid, region, _, _ = _discover_series()
        r = ty.yearbook_read(iid, region=region)
        assert 0 < r["count"] <= 200
        # small limit over the same series must report truthful truncation
        small = ty.yearbook_read(iid, region=region, limit=5)
        assert small["count"] == 5 and small["truncated"] is True

    def test_filter_matching_nothing_returns_empty_envelope(self):
        iid, _, _, _ = _discover_series()
        r = ty.yearbook_read(iid, region="__无此区域__", start_year=1800, end_year=1801)
        assert r == {"results": [], "count": 0, "truncated": False,
                     "next_offset": None}
        assert "status" not in r

    def test_regression_linxiang_numeric_value_over_annotation(self):
        # Real regression (2026-09-20): this cell used to serve "Linxiang
        # City" — the English annotation sibling — non-deterministically.
        # The source table flattens one row into an annotation + total +
        # sub-measures; the fix pins the first numeric sibling (the source
        # row's total, 346.19 亿) deterministically. 3461901.12 =
        # 427614.71 + 1400621.82 + 1633664.59 (一/二/三产), a consistency
        # anchor that this is the 合计 row.
        r = ty.yearbook_read(12209, region="临湘市", start_year=2023, end_year=2023)
        assert r["count"] == 1, r
        assert r["results"][0]["value"] == pytest.approx(3461901.11748462)

    def test_province_series_via_dimension_guard(self):
        # 广东's GDP series lives with an EMPTY region column and the
        # province in dims.admin_region. Anchors: 2023=135673.2,
        # 2024=141633.8 (亿元).
        r = ty.yearbook_read(12209, region="广东", start_year=2023, end_year=2024)
        assert r["count"] == 2, r
        vals = {row["year"]: row["value"] for row in r["results"]}
        assert vals[2023] == pytest.approx(135673.2)
        assert vals[2024] == pytest.approx(141633.8)

    def test_province_cross_section_not_collapsed_by_dedup(self):
        # Real regression (2026-12-04): indicator 12209 / 2023 has 31
        # province-level rows (empty region, province in dims). The old
        # DISTINCT ON (region, data_year) served exactly one of them.
        r = ty.yearbook_read(12209, start_year=2023, end_year=2023, limit=1000)
        provs = {row["province"] for row in r["results"] if row.get("province")}
        assert len(provs) == 31, sorted(provs)
        assert all(row["region"] is None
                   for row in r["results"] if row.get("province"))

    def test_conflicting_column_region_not_overridden_by_dimension(self):
        # Cross-region comparison tables keep ANOTHER region in the column
        # (e.g. region='江苏' with dims.admin_region='广东'): the guard must
        # never serve those rows for a 广东 query.
        r = ty.yearbook_read(12209, region="广东", start_year=2004, end_year=2008)
        assert isinstance(r.get("results"), list), r
        for row in r["results"]:
            assert (row["region"] or "").strip() in ("", "广东"), row

    def test_province_filter_uses_materialized_map_when_dimension_is_absent(self):
        # 12208 stores all 158 county/city rows with dims NULL; the data side
        # materialized (indicator, region) -> sx. Anchor: 2026-10-22 handoff
        # report — 158 regions, sx for every one of them.
        r = ty.yearbook_regions(12208)
        assert r["count"] == 158, r
        assert r["truncated"] is False
        assert {x["province"] for x in r["results"]} == {"山西"}
        assert {x["province_code"] for x in r["results"]} == {"sx"}
        assert r["provinces"] == [{"code": "sx", "name": "山西",
                                   "aliases": ["山西省"]}]

    def test_province_filter_accepts_name_code_and_alias(self):
        for prov in ("山西", "sx", "山西省"):
            r = ty.yearbook_read(12208, province=prov, limit=1000)
            assert isinstance(r.get("results"), list), r
            assert r["count"] == 1000 and r["truncated"] is True, (prov, r)
            assert {row["region"] for row in r["results"]}.isdisjoint({None})
        # The region guard still applies: the region column holds county
        # names, so the province name matches no column value.
        assert ty.yearbook_read(12208, region="山西", limit=10)["count"] == 0

    def test_province_filter_never_mixes_multi_province_rows(self):
        # 211 is a multi-province comparison table (region column = province
        # names): each province filter returns its own rows only.
        sx = ty.yearbook_read(211, province="山西", limit=1000)
        gd = ty.yearbook_read(211, province="广东", limit=1000)
        assert {row["region"] for row in sx["results"]} == {"山西"}
        assert {row["region"] for row in gd["results"]} == {"广东"}

    def test_read_query_plan_is_index_shaped(self):
        iid, region, ymin, ymax = _discover_series()
        rows = ty.domain_query("yearbook_catalog", """
            EXPLAIN SELECT DISTINCT ON (region, data_year)
                   data_year, region, value_num, value, unit
            FROM indicator_values
            WHERE indicator_id = :iid
              AND (region = :region OR ((region IS NULL OR btrim(region) = '')
                   AND dims->>'admin_region' = :region))
              AND data_year BETWEEN :sy AND :ey
            ORDER BY region, data_year, edition_year DESC NULLS LAST,
                     (value_num IS NULL), id
        """, {"iid": iid, "region": region, "sy": ymin, "ey": ymax})
        assert isinstance(rows, list), rows
        plan = "\n".join(r["QUERY PLAN"] for r in rows)
        assert ("Index Scan" in plan) or ("Bitmap" in plan), plan
        assert "Seq Scan on indicator_values" not in plan, plan
