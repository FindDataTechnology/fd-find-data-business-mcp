"""list_concepts must expose the whole catalog, not an unmarked first 500 rows.

Change: fix-business-mcp-list-concepts-truncation. The canonical store has
~2105 concepts; the old tool hardcoded ``LIMIT 500`` and returned a bare list,
so clients could neither see the cut nor fetch the rest.
"""
from __future__ import annotations

import pytest

from fd_find_data_business_mcp import server


class _Concept:
    def __init__(self, i: int) -> None:
        self.id = i

    def toDict(self) -> dict:
        return {"id": self.id, "name_zh": f"概念{self.id}"}


class _Query:
    def __init__(self, rows: list[_Concept]) -> None:
        self._rows = list(rows)
        self._off = 0
        self._lim: int | None = None

    def filter_by(self, **_kw):
        return self

    def count(self) -> int:
        return len(self._rows)

    def order_by(self, *_a):
        return self

    def offset(self, n: int):
        self._off = n
        return self

    def limit(self, n: int):
        self._lim = n
        return self

    def all(self) -> list[_Concept]:
        end = None if self._lim is None else self._off + self._lim
        return self._rows[self._off:end]


class _Session:
    def __init__(self, rows: list[_Concept]) -> None:
        self._rows = rows

    def query(self, _model):
        return _Query(self._rows)

    def close(self) -> None:
        pass


@pytest.fixture()
def fake_catalog(monkeypatch):
    rows = [_Concept(i) for i in range(1, 2106)]  # 2105 concepts
    monkeypatch.setattr(server, "_session", lambda: _Session(rows))
    return rows


def test_response_is_envelope_with_truncation_marker(fake_catalog):
    out = server.list_concepts(limit=500)
    assert isinstance(out, dict)
    assert len(out["results"]) == 500
    assert out["total"] == 2105
    assert out["truncated"] is True
    assert out["next_offset"] == 500


def test_offset_walks_the_catalog(fake_catalog):
    page = server.list_concepts(limit=100, offset=500)
    assert [r["id"] for r in page["results"]] == list(range(501, 601))
    assert page["truncated"] is True
    assert page["next_offset"] == 600


def test_last_page_is_not_truncated(fake_catalog):
    out = server.list_concepts(limit=105, offset=2000)
    assert len(out["results"]) == 105
    assert out["truncated"] is False
    assert out["next_offset"] is None


@pytest.mark.parametrize("limit", [0, 1001])
def test_limit_out_of_range_rejected(fake_catalog, limit):
    with pytest.raises(ValueError):
        server.list_concepts(limit=limit)


def test_negative_offset_rejected(fake_catalog):
    with pytest.raises(ValueError):
        server.list_concepts(offset=-1)
