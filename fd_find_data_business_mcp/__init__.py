"""fd-find-data-business-mcp — internal data adapters for the unified MCP surface.

This package no longer runs an MCP server. It provides adapter functions that
the unified fd-open-data-mcp surface calls via its `read(kind, identity, filters)`
tool. All legacy MCP tools have been removed.

Exports:
- series_router.read_series: unified registry identity -> canonical rows
- tools_yearbook.yearbook_read / yearbook_search_indicators / yearbook_regions
- tools_wb.wb_read / wb_search_indicators
- tools_city.city_read / city_search_variables
- tools_gta.gta_read / gta_search_variables
- tools_law.law_search / law_read (deprecated: use fd-legal-search-mcp)
- tools_legal_docs.legal_docs_search / legal_docs_read (deprecated)
- tools_guide_cases.guide_cases_search / guide_cases_read (deprecated)
- tools_wenshu.wenshu_search / wenshu_read (deprecated)
- tools_firms.ia35_company_search / ia35_reg_counts_read
- tools_daas.daas_list_sources / daas_search_functions / etc.
- tools_registry.registry_coverage
"""
from __future__ import annotations

__version__ = "0.2.0"

# Re-export adapter functions for unified MCP surface consumption
from .series_router import read_series, SeriesRouteError, split_indicator_id
from .tools_yearbook import yearbook_read, yearbook_search_indicators, yearbook_regions, city_wage_read
from .tools_wb import wb_read, wb_search_indicators
from .tools_city import city_read, city_search_variables
from .tools_gta import gta_read, gta_search_variables
from .tools_law import law_search, law_read
from .tools_legal_docs import legal_docs_search, legal_docs_read
from .tools_guide_cases import guide_cases_search, guide_cases_read
from .tools_wenshu import wenshu_search, wenshu_read
from .tools_firms import ia35_company_search, ia35_reg_counts_read
from .tools_daas import (
    daas_list_sources,
    daas_search_functions,
    daas_get_function_detail,
    daas_list_indicators,
    daas_get_indicator,
    daas_list_rules,
    daas_search_entities,
    daas_get_entity,
)
from .tools_registry import registry_coverage

__all__ = [
    # Core router
    "read_series",
    "SeriesRouteError",
    "split_indicator_id",
    # Yearbook
    "yearbook_read",
    "yearbook_search_indicators",
    "yearbook_regions",
    "city_wage_read",
    # World Bank
    "wb_read",
    "wb_search_indicators",
    # City panel
    "city_read",
    "city_search_variables",
    # GTA
    "gta_read",
    "gta_search_variables",
    # Legal (deprecated - use fd-legal-search-mcp)
    "law_search",
    "law_read",
    "legal_docs_search",
    "legal_docs_read",
    "guide_cases_search",
    "guide_cases_read",
    "wenshu_search",
    "wenshu_read",
    # Firms
    "ia35_company_search",
    "ia35_reg_counts_read",
    # DAAS catalog
    "daas_list_sources",
    "daas_search_functions",
    "daas_get_function_detail",
    "daas_list_indicators",
    "daas_get_indicator",
    "daas_list_rules",
    "daas_search_entities",
    "daas_get_entity",
    # Registry
    "registry_coverage",
]