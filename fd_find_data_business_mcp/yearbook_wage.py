"""Mine city-level average wage from the already-ingested yearbook_catalog.

Why this exists: the structured store already holds ~800k parsed yearbook tables
(raw cells in ``table_cells`` + ``indicator_values``). NBS stopped publishing
city wage after 2019 and provincial sites are per-province JS portals / PDFs, so
standing up 30 crawlers is wasteful. Instead we reuse the tables we *already
downloaded*: pick the right table for a province+year and read the overall
per-city value straight out of its stored cells. No network.

``city_wage_read``'s strict indicator path serves only tables where every region
has exactly one numeric value; by-industry / year-series tables (one region many
rows) are refused there. This module reconstructs those tables' grids from
``table_cells`` and extracts one value per city across the common orientations:

1. single-value (rows=city, a "平均工资" column)
2. by-industry (rows=city, an industry matrix with a "总计/合计" column)
3. transposed (rows=industry, an "合计" row over region columns)
4. year-series (rows=city, year columns) -> take the target-year column

``parse_wage_grid`` is pure and unit-tested; ``mine_city_wage`` does the SQL.
"""
from __future__ import annotations

import re

__all__ = ["caliber_of", "parse_wage_grid", "mine_city_wage"]

_CITY_SUFFIX = ("市", "州", "盟", "区")
_TOTAL = ("全省", "合计", "总计", "全区", "全省合计", "全省总计", "地区", "项目", "单位", "注")
_WS = re.compile(r"[\s 　]+")
_YEAR = re.compile(r"^(19|20)\d{2}$")
_CJK = re.compile(r"[一-鿿]")


def _sq(s: str) -> str:
    return _WS.sub("", s or "").strip()


def caliber_of(title: str) -> str | None:
    """One-value-per-city table -> caliber; otherwise None (same rule as the crawler)."""
    if any(b in title for b in ("分组", "规模以上", "登记注册", "指数", "控股", "经济类型")):
        return None
    if not any(m in title for m in ("各市", "分市", "设区市", "各设区市", "州市",
                                    "市（州）", "市(州)", "各市州", "市区", "分地区", "各地区", "地市")):
        return None
    if "私营" in title and "非私营" not in title:
        return "urban_private"
    if "在岗" in title:
        return "urban_on_post"
    return "urban_unit"


def _value_col(rows: list[list[str]], data_start: int) -> int | None:
    header_start = 0
    for i in range(data_start):
        joined = " ".join(_sq(c) for c in rows[i])
        if "地区" in joined or "Region" in joined or "城市" in joined:
            header_start = i
            break
    skip = ("全省", "合计", "总计", "全区", "全省合计", "全省总计")
    header_rows = [r for r in range(header_start, data_start)
                   if not (_sq(rows[r][0]) in skip or _sq(rows[r][0]).endswith(("市", "州", "盟")))]
    width = max((len(r) for r in rows), default=0)
    headers = [" ".join(_sq(rows[r][c]) for r in header_rows if c < len(rows[r]) and _sq(rows[r][c]))
               for c in range(width)]
    for c, t in enumerate(headers):
        if "平均工资" in t and "在岗" not in t:
            return c
    for c, t in enumerate(headers):
        if "平均工资" in t:
            return c
    for c, t in enumerate(headers):
        if "总计" in t or "合计" in t or "Total" in t:
            return c
    return None


def _parse_transposed(rows: list[list[str]]) -> list[dict]:
    r_total = next((i for i, row in enumerate(rows) if _sq(row[0]) in ("合计", "总计", "全部", "Total")), None)
    if r_total is None:
        return []
    hdr = None
    for i in range(r_total - 1, -1, -1):
        if sum(1 for x in (_sq(c) for c in rows[i][2:]) if x and _CJK.search(x)) >= 2:
            hdr = i
            break
    if hdr is None:
        return []
    out = []
    total = rows[r_total]
    for c in range(2, len(total)):
        name = _sq(rows[hdr][c]) if c < len(rows[hdr]) else ""
        if not name or not _CJK.search(name) or any(t in name for t in _TOTAL):
            continue
        try:
            v = float(_sq(total[c]))
        except ValueError:
            continue
        if v > 0:
            out.append({"city": name, "value": v})
    return out


def _parse_year_series(rows: list[list[str]], preferred: int) -> list[dict]:
    year_cols: dict[int, int] = {}
    first = None
    for i, row in enumerate(rows):
        ys = [_sq(c) for c in row]
        hits = [c for c, x in enumerate(ys) if _YEAR.match(x)]
        if len(hits) >= 2:
            if first is None:
                first = i
            for c in hits:
                year_cols.setdefault(int(ys[c]), c)
    if not year_cols or first is None:
        return []
    le = [y for y in year_cols if y <= preferred]
    target = preferred if preferred in year_cols else (max(le) if le else max(year_cols))
    col = year_cols[target]
    out = []
    for row in rows[first + 1:]:
        name = _sq(row[0]) if row else ""
        if not name or not name.endswith(_CITY_SUFFIX) or any(t in name for t in _TOTAL):
            continue
        try:
            v = float(_sq(row[col]))
        except (ValueError, IndexError):
            continue
        if 10_000 <= v <= 50_000_000:
            out.append({"city": name, "value": v, "year": target})
    return out


def parse_wage_grid(rows: list[list[str]], target_year: int) -> list[dict]:
    """Reconstruct one wage table's grid -> [{city, value[, year]}] (pure)."""
    if not rows:
        return []
    data_start = None
    for i, row in enumerate(rows):
        name = _sq(row[0]) if row else ""
        if name and name.endswith(_CITY_SUFFIX) and not any(t in name for t in _TOTAL):
            data_start = i
            break
    if data_start is None:
        return _parse_transposed(rows) or _parse_year_series(rows, target_year)
    if any(any(_YEAR.match(_sq(c)) for c in rows[r]) for r in range(data_start)):
        return _parse_year_series(rows, target_year)
    vcol = _value_col(rows, data_start)
    if vcol is None:
        hits: dict[int, int] = {}
        n = 0
        for row in rows[data_start:]:
            name = _sq(row[0]) if row else ""
            if not name or not name.endswith(_CITY_SUFFIX) or any(t in name for t in _TOTAL):
                continue
            n += 1
            for c in range(1, len(row)):
                try:
                    float(_sq(row[c]))
                    hits[c] = hits.get(c, 0) + 1
                except ValueError:
                    pass
        if not hits or n == 0:
            return _parse_transposed(rows)
        vcol = max(hits, key=lambda c: (hits[c], -c))
    out = []
    for row in rows[data_start:]:
        name = _sq(row[0]) if row else ""
        if not name or not name.endswith(_CITY_SUFFIX) or any(t in name for t in _TOTAL):
            continue
        try:
            v = float(_sq(row[vcol]) if vcol < len(row) else "")
        except ValueError:
            continue
        if v > 0:
            out.append({"city": name, "value": v})
    return out or _parse_transposed(rows)


_CAND_SQL = """
SELECT i.id AS id, i.std_name AS name, i.source_table_ref AS tbl,
       (i.std_name LIKE '%非私营%')::int AS s_non_priv,
       (i.std_name LIKE '%就业人员%')::int AS s_emp,
       (i.std_name LIKE '%在岗%')::int AS s_onpost,
       (i.std_name LIKE '%行业%')::int AS s_industry
FROM indicators i
JOIN indicator_values iv ON iv.indicator_id = i.id
WHERE :code = ANY(i.province_codes)
  AND iv.data_year = :year
  AND i.std_name LIKE '%平均工资%'
  AND i.source_table_ref IS NOT NULL
  AND (i.std_name LIKE '%各市%' OR i.std_name LIKE '%分市%' OR i.std_name LIKE '%设区%'
       OR i.std_name LIKE '%市(州)%' OR i.std_name LIKE '%市（州）%'
       OR i.std_name LIKE '%分地区%' OR i.std_name LIKE '%州市%' OR i.std_name LIKE '%各市州%')
GROUP BY i.id, i.std_name, i.source_table_ref
ORDER BY s_non_priv DESC, s_emp DESC, s_onpost ASC, s_industry ASC, i.id DESC
LIMIT 15
"""


def _grid(domain_query, table_id: int) -> list[list[str]]:
    cells = domain_query(
        "yearbook_catalog",
        "SELECT r, c, v FROM table_cells WHERE table_id = :t ORDER BY r, c",
        {"t": int(table_id)},
    )
    if isinstance(cells, dict) or not cells:
        return []
    g: dict[int, dict[int, str]] = {}
    for row in cells:
        g.setdefault(int(row["r"]), {})[int(row["c"])] = row["v"] or ""
    if not g:
        return []
    width = max(max(d) for d in g.values()) + 1
    return [[g.get(r, {}).get(c, "") for c in range(width)] for r in range(max(g) + 1)]


def mine_city_wage(domain_query, province_code: str, year: int) -> dict | None:
    """Serve city wage for one province+year from the stored yearbook tables.

    Returns ``None`` when no stored table yields a clean per-city figure, else
    ``{"indicator", "caliber", "results": [{region, value, unit}]}``.
    """
    cands = domain_query("yearbook_catalog", _CAND_SQL, {"code": province_code, "year": int(year)})
    if isinstance(cands, dict) or not cands:
        return None
    for cand in cands:
        cal = caliber_of(cand["name"])
        if cal is None or cand.get("tbl") is None:
            continue
        grid = _grid(domain_query, cand["tbl"])
        if not grid:
            continue
        recs = parse_wage_grid(grid, int(year))
        if not recs:
            continue
        # Plausibility: an annual city wage is >=1000 (and <50M) yuan. A table
        # whose "平均工资" column is really an index/growth/万元 ratio (e.g. 云南
        # 各州市县 9.4063) must be refused, not served — refuse over guess.
        vals = [r for r in recs if 1000 <= r["value"] <= 50_000_000]
        if len(vals) < max(2, len(recs) // 2):
            continue
        recs = vals
        used_year = recs[0].get("year", int(year))
        return {
            "indicator": cand["name"],
            "caliber": cal,
            "data_year": used_year,
            "results": [{"region": r["city"], "value": float(r["value"]), "unit": "元"}
                        for r in recs],
        }
    return None
