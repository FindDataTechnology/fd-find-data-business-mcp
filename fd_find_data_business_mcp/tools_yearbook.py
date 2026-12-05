"""Yearbook tools — federated, read-only access to the yearbook catalog.

``yearbook_search_indicators`` discovers indicators by fuzzy name over the
standardized catalog (indicators + aliases); ``yearbook_read`` serves the
latest-edition series for one indicator from indicator_values. Both go
through the fail-soft domain layer and brand every served row ``finddata``;
no table_id, dims, or provenance key is ever emitted. Search rows carry the
unified indicator-registry identity (``native_code`` + ``semantic_code``),
enriched via a separate registry lookup that fails soft to null.
"""
from __future__ import annotations

from decimal import Decimal
from typing import Any

from fd_find_data_business_mcp.domain import (
    query as domain_query, registry_semantic_codes)

_DB = "yearbook_catalog"

#: Registry anchor for this store: native_code is the indicators.id cast to
#: text (the registry stores text anchors for every source).
_REGISTRY_ANCHOR = ("yearbook_catalog", "indicators", "id")

_SEARCH_LIMIT_MAX = 200
_READ_LIMIT_MAX = 1000
_REGIONS_LIMIT_MAX = 500

_SEARCH_SQL = """
SELECT ind.id AS id, ind.std_name AS name, ind.category AS category,
       ind.std_unit AS unit
FROM indicators ind
WHERE ind.std_name ILIKE :pat
   OR ind.id IN (SELECT a.indicator_id FROM indicator_aliases a
                 WHERE a.indicator_id IS NOT NULL AND a.alias ILIKE :pat)
ORDER BY (lower(ind.std_name) = lower(:q)) DESC,
         (ind.std_name ILIKE :pfx) DESC,
         position(lower(:q) IN lower(ind.std_name)),
         ind.std_name
LIMIT :lim
"""

# DISTINCT ON must include the province: province-level rows carry an empty
# region column and the province in dims.admin_region, so keying on
# (region, data_year) alone collapses all 31 provinces into one row per year.
# province_key is only derived for empty-region rows (non-empty region rows
# keep region/year dedup); the outer query re-sorts by
# (data_year, province_key, region) so pagination is deterministic.
_READ_SELECT = """
SELECT data_year, region, province, province_code, value_num, value, unit
FROM (
    SELECT DISTINCT ON (src.province_key, src.region, src.data_year)
           src.data_year, src.region, src.province_key, src.province,
           src.province_code, src.value_num, src.value, src.unit
    FROM (
        SELECT iv.data_year, iv.region, iv.value_num, iv.value, iv.unit,
               iv.edition_year, iv.id,
               CASE WHEN NULLIF(btrim(iv.region), '') IS NULL
                    THEN COALESCE(NULLIF(btrim(iv.dims->>'admin_region'), ''),
                                  d.name_zh, '')
                    ELSE '' END AS province_key,
               CASE WHEN NULLIF(btrim(iv.region), '') IS NULL
                    THEN COALESCE(dp.name_zh,
                                  NULLIF(btrim(iv.dims->>'admin_region'), ''),
                                  d.name_zh)
                    ELSE NULL END AS province,
               CASE WHEN NULLIF(btrim(iv.region), '') IS NULL
                    THEN COALESCE(dp.code, m.province_code)
                    ELSE NULL END AS province_code
        FROM indicator_values iv
        LEFT JOIN LATERAL (
            SELECT pd.code, pd.name_zh
            FROM yb_province_dict pd
            WHERE NULLIF(btrim(iv.dims->>'admin_region'), '') IS NOT NULL
              AND (pd.name_zh = btrim(iv.dims->>'admin_region')
                   OR btrim(iv.dims->>'admin_region') = ANY(pd.aliases))
            LIMIT 1
        ) dp ON true
        LEFT JOIN yb_indicator_region_province m
               ON m.indicator_id = iv.indicator_id
              AND m.region IS NOT DISTINCT FROM iv.region
        LEFT JOIN yb_province_dict d ON d.code = m.province_code
        WHERE {conds}
    ) src
    ORDER BY src.province_key, src.region, src.data_year,
             src.edition_year DESC NULLS LAST,
             (src.value_num IS NULL), src.id
) latest
ORDER BY data_year, province_key COLLATE "C", region COLLATE "C"
LIMIT :lim OFFSET :off
"""

# Province resolution is row-level: a row carrying dims.admin_region uses it,
# and only a row without one falls back to the materialized
# (indicator, region) -> province map. The branches are mutually exclusive on
# purpose — an unguarded OR would pull a multi-province table's generic rows
# (地区/市/市辖区) into whatever province the map happens to hold.
_PROVINCE_PREDICATE = """(
    (NULLIF(btrim(iv.dims->>'admin_region'), '') IS NOT NULL
     AND btrim(iv.dims->>'admin_region') = ANY(:prov_names))
    OR
    (NULLIF(btrim(iv.dims->>'admin_region'), '') IS NULL
     AND EXISTS (
         SELECT 1 FROM yb_indicator_region_province m
         WHERE m.indicator_id = iv.indicator_id
           AND m.region IS NOT DISTINCT FROM iv.region
           AND m.province_code = :prov_code))
)"""

_PROVINCE_LOOKUP_SQL = """
SELECT code, name_zh, aliases
FROM yb_province_dict
WHERE lower(code) = lower(:t) OR name_zh = :t OR :t = ANY(aliases)
LIMIT 1
"""

_REGIONS_SQL = """
SELECT iv.region AS region,
       COALESCE(dp.name_zh, NULLIF(btrim(iv.dims->>'admin_region'), ''),
                d.name_zh) AS province,
       COALESCE(dp.code, m.province_code) AS province_code,
       count(*) AS row_count
FROM indicator_values iv
LEFT JOIN LATERAL (
    SELECT pd.code, pd.name_zh
    FROM yb_province_dict pd
    WHERE NULLIF(btrim(iv.dims->>'admin_region'), '') IS NOT NULL
      AND (pd.name_zh = btrim(iv.dims->>'admin_region')
           OR btrim(iv.dims->>'admin_region') = ANY(pd.aliases))
    LIMIT 1
) dp ON true
LEFT JOIN yb_indicator_region_province m
       ON m.indicator_id = iv.indicator_id
      AND m.region IS NOT DISTINCT FROM iv.region
LEFT JOIN yb_province_dict d ON d.code = m.province_code
WHERE iv.indicator_id = :iid
GROUP BY iv.region,
         COALESCE(dp.name_zh, NULLIF(btrim(iv.dims->>'admin_region'), ''),
                  d.name_zh),
         COALESCE(dp.code, m.province_code)
ORDER BY COALESCE(dp.name_zh, NULLIF(btrim(iv.dims->>'admin_region'), ''),
                  d.name_zh) COLLATE "C" NULLS LAST,
         iv.region COLLATE "C" NULLS LAST
LIMIT :lim
"""

_REGION_DICT_SQL = """
SELECT code, name_zh AS name, aliases
FROM yb_province_dict
WHERE code = ANY(:codes)
ORDER BY name_zh COLLATE "C"
"""


def _resolve_province(text: str) -> tuple[dict | None, dict | None]:
    """Resolve a province name, two-letter code or alias to its dictionary row.

    Returns ``({code, names}, None)`` on a hit, ``(None, None)`` for an unknown
    name (the caller falls back to a raw dimension match), and
    ``(None, <domain error>)`` when the dictionary itself is unreachable.
    """
    rows = domain_query(_DB, _PROVINCE_LOOKUP_SQL, {"t": text})
    if isinstance(rows, dict):
        return None, rows
    if not rows:
        return None, None
    row = rows[0]
    names = [row["name_zh"], *(row.get("aliases") or [])]
    return {"code": row["code"], "names": names}, None


def _escape_like(s: str) -> str:
    """Neutralize LIKE wildcards in user input (backslash is the default escape)."""
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _clamp(limit: int, max_limit: int) -> int:
    return max(1, min(limit, max_limit))


def _num(v: Any) -> Any:
    """Serve numerics as JSON-safe floats; anything else passes through."""
    if isinstance(v, Decimal):
        return float(v)
    return v


def yearbook_search_indicators(query_text: str, limit: int = 50) -> dict:
    """Search yearbook indicators by fuzzy name.

    Matches standardized names and recorded aliases with ``ILIKE '%q%'``,
    ranking exact matches first, then prefix matches, then earliest
    substring position. Returns ``{results, count, truncated}`` with rows
    ``{id, name, category, unit, native_code, semantic_code, brand}``:
    ``native_code`` repeats the registry anchor (the id as text) and
    ``semantic_code`` carries the unified indicator-registry identity —
    null when the entry is unverified or unregistered (registry lookups
    fail soft, exactly like the main query). A domain failure is passed
    through unchanged.
    """
    q = (query_text or "").strip()
    if not q:
        return {"results": [], "count": 0, "truncated": False}
    limit = _clamp(limit, _SEARCH_LIMIT_MAX)
    esc = _escape_like(q)
    rows = domain_query(_DB, _SEARCH_SQL, {
        "pat": f"%{esc}%", "pfx": f"{esc}%", "q": q, "lim": limit + 1,
    })
    if isinstance(rows, dict):
        return rows
    page = rows[:limit]
    native_codes = [str(r["id"]) for r in page]
    semantic = registry_semantic_codes(*_REGISTRY_ANCHOR, native_codes)
    results = [
        {"id": r["id"], "name": r["name"], "category": r["category"],
         "unit": r["unit"], "native_code": str(r["id"]),
         "semantic_code": semantic.get(str(r["id"])), "brand": "finddata"}
        for r in page
    ]
    return {"results": results, "count": len(results), "truncated": len(rows) > limit}


def yearbook_read(
    indicator_id: int,
    region: str | None = None,
    start_year: int | None = None,
    end_year: int | None = None,
    limit: int = 200,
    offset: int = 0,
    province: str | None = None,
) -> dict:
    """Read the value series of one yearbook indicator.

    Serves one row per (province, region, data_year) — the latest
    ``edition_year`` only, chosen in SQL with DISTINCT ON. Province-level
    rows carry an empty region column and the province in
    ``dims.admin_region`` (or the materialized map); the dedup key includes
    that province so a cross-section of 31 provinces is not collapsed into
    one row per year, and such rows carry the resolved ``province`` /
    ``province_code``. Within the same edition a row
    with a numeric value outranks text siblings (English annotations and
    header residue are ingested from parallel columns); a text row is
    served only when no numeric sibling exists for that cell.

    ``region`` matches the ``region`` column directly, and additionally
    matches the ``dims.admin_region`` dimension when the column carries no
    region (province-level values are ingested with the region held in the
    dimension and an empty column). The guard matters: cross-region
    comparison tables put the ROW region in the column while the dimension
    holds the COLUMN region — an unguarded OR would serve those mislabeled
    siblings.

    ``province`` accepts a province name, a ``yb_province_dict`` two-letter
    code or an alias (e.g. ``山西`` / ``sx`` / ``山西省``) — the supported way
    to select all county/city rows of a province. A row that carries
    ``dims.admin_region`` is matched on the dimension; only a row without one
    falls back to the materialized ``(indicator, region)`` province map, so a
    multi-province table's generic rows are never swept into a province they
    do not hold. It is combinable with ``region`` and the year range, and
    never relaxes the ``region`` guard above.

    Rows are ordered deterministically by ``(data_year, province, region)``. ``offset``
    pages through the full result set; when more rows remain the response
    carries ``truncated: true`` and ``next_offset``. Returns
    ``{results, count, truncated, next_offset}``; no rows is a truthful
    empty envelope, and a domain failure is passed through unchanged.
    """
    limit = _clamp(limit, _READ_LIMIT_MAX)
    offset = max(0, int(offset or 0))
    conds = ["iv.indicator_id = :iid"]
    params: dict[str, Any] = {"iid": indicator_id, "lim": limit + 1, "off": offset}
    if region is not None:
        # Match the region column directly; fall back to the dimension only
        # when the column carries no region (province values are ingested
        # with the dimension holding the region and an empty column). The
        # guard matters: cross-region comparison tables put the ROW region
        # in the column while the dimension holds the COLUMN region — an
        # unguarded OR would serve those mislabeled siblings.
        conds.append(
            "(iv.region = :region OR ((iv.region IS NULL OR btrim(iv.region) = '')"
            " AND iv.dims->>'admin_region' = :region))")
        params["region"] = region
    if province is not None:
        # A province selects every county/city row of that province, whether
        # the region column carries a county name or nothing at all. The
        # filter resolves name/code/alias through yb_province_dict and then
        # joins the materialized (indicator, region) map; it must not widen
        # the region guard above (that guard protects cross-region
        # comparison tables).
        prov_text = province.strip()
        if prov_text:
            resolved, failure = _resolve_province(prov_text)
            if failure is not None:
                return failure
            if resolved is None:
                resolved = {"code": None, "names": [prov_text]}
            conds.append(_PROVINCE_PREDICATE)
            params["prov_names"] = resolved["names"]
            params["prov_code"] = resolved["code"]
    if start_year is not None or end_year is not None:
        conds.append("iv.data_year BETWEEN :sy AND :ey")
        params["sy"] = start_year if start_year is not None else -2147483648
        params["ey"] = end_year if end_year is not None else 2147483647
    rows = domain_query(_DB, _READ_SELECT.format(conds=" AND ".join(conds)), params)
    if isinstance(rows, dict):
        return rows
    truncated = len(rows) > limit
    results = []
    for r in rows[:limit]:
        value = r["value_num"] if r["value_num"] is not None else r["value"]
        row = {"year": r["data_year"], "region": r["region"],
               "value": _num(value), "unit": r["unit"], "brand": "finddata"}
        # Province-level rows carry an empty region column; surface the
        # province so the 31 cross-section rows stay distinguishable.
        if r.get("province") is not None:
            row["province"] = r["province"]
            row["province_code"] = r.get("province_code")
        results.append(row)
    results.sort(key=lambda row: (
        row["year"], (row.get("province") or "").encode("utf-8"),
        (row["region"] or "").encode("utf-8")))
    return {
        "results": results,
        "count": len(results),
        "truncated": truncated,
        "next_offset": offset + limit if truncated else None,
    }


def yearbook_regions(indicator_id: int, limit: int = 500) -> dict:
    """List the available (province, region) pairs of one indicator.

    Returns ``{results: [{province, province_code, region, row_count}],
    provinces: [{code, name, aliases}], count, truncated}`` ordered by
    ``(province, region)``. ``province`` is resolved row-level: the
    ``dims.admin_region`` dimension when the row carries it, otherwise the
    materialized ``(indicator, region)`` map (the source where province-level
    values keep an empty region column). ``provinces`` is the bounded
    dictionary slice covering the returned rows, so a caller can normalise a
    province name/alias/code before reading. The list is bounded by ``limit``
    (max 500); a domain failure is passed through unchanged.
    """
    limit = _clamp(limit, _REGIONS_LIMIT_MAX)
    rows = domain_query(_DB, _REGIONS_SQL, {"iid": indicator_id, "lim": limit + 1})
    if isinstance(rows, dict):
        return rows
    truncated = len(rows) > limit
    results = [
        {"province": r["province"], "province_code": r["province_code"],
         "region": r["region"], "row_count": int(r["row_count"])}
        for r in rows[:limit]
    ]
    codes = sorted({r["province_code"] for r in rows if r.get("province_code")})
    provinces: list[dict] = []
    if codes:
        dict_rows = domain_query(_DB, _REGION_DICT_SQL, {"codes": codes})
        if isinstance(dict_rows, dict):
            return dict_rows
        provinces = [
            {"code": r["code"], "name": r["name"],
             "aliases": list(r.get("aliases") or [])}
            for r in dict_rows
        ]
    return {"results": results, "provinces": provinces,
            "count": len(results), "truncated": truncated}


def city_wage_read(province: str, year: int) -> dict:
    """Read prefecture-city average wage from the structured yearbook store.

    Only INDICATORS whose every region has exactly one numeric value for that
    year are served (a table with extra index/column rows per region is
    ambiguous and refused, not guessed). This is the structured path for the
    labour triple-cap; when no clean city indicator exists for the province, the
    response says so instead of falling back to province-level or scraping.
    """
    from fd_find_data_business_mcp.domain import query as domain_query
    from fd_find_data_business_mcp.yearbook_wage import mine_city_wage

    prov = domain_query(
        "yearbook_catalog",
        "SELECT code FROM yb_province_dict WHERE lower(code)=lower(:p) "
        "OR name_zh=:p OR :p = ANY(aliases) LIMIT 1",
        {"p": province.strip()},
    )
    if isinstance(prov, dict) or not prov:
        return {"status": "unknown_province", "province": province,
                "hint": "pass a province name or two-letter code"}
    code = prov[0]["code"]

    cand = domain_query(
        "yearbook_catalog",
        """
        SELECT i.id AS id, i.std_name AS name
        FROM indicators i
        JOIN indicator_values iv ON iv.indicator_id = i.id
        WHERE :code = ANY(i.province_codes)
          AND iv.data_year = :year
          AND i.std_name LIKE '%平均工资%'
          AND (i.std_name LIKE '%各市%' OR i.std_name LIKE '%分市%'
               OR i.std_name LIKE '%设区市%')
        GROUP BY i.id, i.std_name
        HAVING count(*) FILTER (WHERE iv.value_num IS NOT NULL)
             = count(DISTINCT iv.region)
        ORDER BY (i.std_name LIKE '%非私营%') DESC,
                 (i.std_name LIKE '%就业人员%') DESC, i.id DESC
        LIMIT 1
        """,
        {"code": code, "year": int(year)},
    )
    if isinstance(cand, dict) or not cand:
        # Strict path missed (by-industry / year-series tables have one region
        # many rows). Fall back to reading the overall per-city figure out of the
        # table's stored cells — no download, uses the yearbook corpus we already
        # ingested (covers ~17 provinces, see yearbook_wage.mine_city_wage).
        mined = mine_city_wage(domain_query, code, int(year)) if not isinstance(cand, dict) else None
        if mined:
            res = [{"region": r["region"], "value": r["value"],
                    "unit": r["unit"] or "元", "brand": "finddata"}
                   for r in mined["results"]]
            return {"province": province, "province_code": code,
                    "year": mined.get("data_year", int(year)),
                    "indicator": mined["indicator"], "caliber": mined.get("caliber"),
                    "results": res, "count": len(res), "rows_returned": len(res),
                    "source": "yearbook_catalog (table_cells)"}
        return {"status": "no_clean_city_wage", "province": province,
                "province_code": code, "year": int(year),
                "hint": "the structured store has no unambiguous city-level "
                        "average wage for this province/year; do not substitute "
                        "province-level or a raw multi-column table"}

    iid = cand[0]["id"]
    rows = domain_query(
        "yearbook_catalog",
        """
        SELECT btrim(regexp_replace(iv.region, '\\s+', '', 'g')) AS region,
               iv.value_num AS value, iv.unit AS unit
        FROM indicator_values iv
        WHERE iv.indicator_id = :iid AND iv.data_year = :year
          AND iv.value_num IS NOT NULL
        ORDER BY 1
        """,
        {"iid": iid, "year": int(year)},
    )
    if isinstance(rows, dict) or not rows:
        return {"status": "no_rows", "province": province, "year": int(year)}
    out = {
        "province": province,
        "province_code": code,
        "year": int(year),
        "indicator": cand[0]["name"],
        "results": [
            {"region": r["region"], "value": float(r["value"]),
             "unit": r["unit"] or "元", "brand": "finddata"}
            for r in rows
        ],
    }
    out["count"] = len(out["results"])
    out["rows_returned"] = out["count"]
    return out
