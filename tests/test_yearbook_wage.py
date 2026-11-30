"""Unit tests for the store-mining city-wage extractor (no DB, no network).

Grids are faithful to the real stored tables we mined from yearbook_catalog:
甘肃 4-19 (by-industry), 山东 4-8 (by-industry incl 总计), 青海 4-11 (transposed),
四川 4-12 / 河南 4-16 (year-series), plus 贵州 25-3 stacked headcount block.
"""
import pytest

from fd_find_data_business_mcp import yearbook_wage as yw


def test_caliber_of():
    assert yw.caliber_of("各市城镇非私营单位就业人员平均工资(2024年)") == "urban_unit"
    assert yw.caliber_of("各市城镇私营单位就业人员平均工资") == "urban_private"
    assert yw.caliber_of("各市按行业分城镇非私营单位在岗职工平均工资") == "urban_on_post"
    # not one-value-per-city -> rejected
    assert yw.caliber_of("分行业城镇非私营单位就业人员平均工资") is None
    assert yw.caliber_of("各市规模以上单位就业人员工资总额和平均工资") is None
    assert yw.caliber_of("分市城镇非私营单位就业人员平均工资和指数") is None


def test_by_industry_total_column():
    grid = [
        ["4-8  各市按行业分...", "", "", ""],
        ["单位:元", "", "", ""],
        ["地  区", "Region", "总 计\nTot", "农、林、牧、渔业"],
        ["全    省", "Total", "108130.75", "75173.06"],
        ["济 南 市", "Jinan", "130346.96", "106272.28"],
        ["青 岛 市", "Qingdao", "129816.09", "93605.34"],
    ]
    got = {r["city"]: r["value"] for r in yw.parse_wage_grid(grid, 2024)}
    assert got == {"济南市": pytest.approx(130346.96), "青岛市": pytest.approx(129816.09)}


def test_transposed_total_row():
    grid = [
        ["4-11 分行业分地区...", "", "", "", ""],
        ["项    目", "Item", "", "", ""],
        ["", "", "全 省", "西宁", "海东"],
        ["", "", "Province", "Xining", "Haidong"],
        ["合计", "Total", "122787", "122139.8", "113567.0"],
        ["农林牧渔业", "Agriculture", "50330", "61499.67", "51000.41"],
        ["采矿业", "Mining", "198977", "140034.1", "43306.24"],
    ]
    got = {r["city"]: r["value"] for r in yw.parse_wage_grid(grid, 2024)}
    assert got == {"西宁": pytest.approx(122139.8), "海东": pytest.approx(113567.0)}


def test_year_series_takes_target_year():
    grid = [
        ["4-12 各市(州)城镇非私营...", "", "", ""],
        ["市(州)", "Region", "2014", "2024"],
        ["全  省", "Sichuan", "52555", "110000"],
        ["成都市", "Chengdu", "59827", "120000"],
    ]
    recs = yw.parse_wage_grid(grid, 2024)
    assert {r["city"]: r["value"] for r in recs} == {"成都市": 120000.0}
    assert all(r["year"] == 2024 for r in recs)


def test_year_series_drops_headcount_block():
    grid = [
        ["25-3 各市(州)...", "", "", ""],
        ["市(州)名称", "City", "2023", "2024"],
        ["贵阳市", "Guiyang", "86.04", "90.23"],       # 人数（万人）
        ["贵阳市", "Guiyang", "118000", "121000"],     # 工资（元）
    ]
    got = {r["city"]: r["value"] for r in yw.parse_wage_grid(grid, 2024)}
    assert got == {"贵阳市": 121000.0}


def test_mine_returns_none_without_table():
    # domain_query yields no candidate -> None (no crash)
    def dq(db, sql, params):
        return []

    assert yw.mine_city_wage(dq, "zz", 2024) is None


def test_mine_refuses_implausible_values():
    # A "平均工资" table whose values are really an index/ratio (e.g. 9.4) must be
    # refused, not served as 9.4 元.
    def dq(db, sql, params):
        if "FROM indicators" in sql:
            return [{"id": 1, "name": "各市城镇非私营单位就业人员平均工资",
                     "tbl": 99, "s_non_priv": 1, "s_emp": 1, "s_onpost": 0, "s_industry": 0}]
        # table_cells: a grid of tiny (implausible) values
        return [
            {"r": 0, "c": 0, "v": "4-13 各市..."},
            {"r": 1, "c": 0, "v": "地  区"}, {"r": 1, "c": 1, "v": "Region"}, {"r": 1, "c": 2, "v": "平均工资"},
            {"r": 2, "c": 0, "v": "郑州市"}, {"r": 2, "c": 2, "v": "9.4"},
            {"r": 3, "c": 0, "v": "开封市"}, {"r": 3, "c": 2, "v": "8.1"},
        ]

    assert yw.mine_city_wage(dq, "zz", 2024) is None
