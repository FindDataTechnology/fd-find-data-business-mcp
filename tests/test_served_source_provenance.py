"""Served legal-domain rows must keep their business ``source`` and provenance.

Change: fix-business-mcp-strip-source-provenance. ``server._strip`` used to
delete every key named ``source`` recursively, so the served response lost
both ``row.source`` and ``row.provenance.source``. Other domains keep the old
upstream-provider scrubbing.
"""
from __future__ import annotations

from fd_find_data_business_mcp import server, tools_law, tools_legal_docs

_PROV_ELEMENT = {"source": "law_db.laws", "stable_id": "1", "as_of": "2024-01-01"}


def _payload() -> dict:
    return {
        "results": [{
            "id": 1,
            "title": "民法典",
            "source": "gov-rules-library",
            "source_label_zh": "政府规章库",
            "provenance": dict(_PROV_ELEMENT),
            "source_used": "eastmoney",
            "real_source": "x",
        }],
        "count": 1,
    }


def test_law_search_served_response_preserves_source_and_provenance(monkeypatch):
    monkeypatch.setattr(tools_law, "law_search", lambda *a, **k: _payload())
    row = server.law_search("民法典")["results"][0]
    assert row["source"] == "gov-rules-library"
    assert row["provenance"]["source"] == "law_db.laws"
    assert "source_used" not in row and "real_source" not in row


def test_legal_docs_search_served_response_preserves_source(monkeypatch):
    monkeypatch.setattr(
        tools_legal_docs, "legal_docs_search", lambda *a, **k: _payload())
    row = server.legal_docs_search("条例")["results"][0]
    assert row["source"] == "gov-rules-library"
    assert row["provenance"]["source"] == "law_db.laws"


def test_non_legal_strip_still_drops_upstream_source():
    assert server._strip({"source": "upstream", "value": 1}) == {"value": 1}
