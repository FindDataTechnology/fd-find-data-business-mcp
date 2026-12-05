"""Consumers must read through `fd_open_data_mcp.core`, not the internals it wraps.

Source-level check: a second implementation, or a direct reach into
``fetch.*`` / ``ai_search``, is exactly what the shared data-fetch surface
replaces. CI runs this without the heavy runtime deps.
"""

from __future__ import annotations

from pathlib import Path

PKG = Path(__file__).resolve().parents[1] / "fd_find_data_business_mcp"

FORBIDDEN = (
    "from fd_open_data_mcp.fetch.",
    "from fd_open_data_mcp.ai_search import",
    "from fd_open_data_mcp import engines",
)

#: The coverage/degradation reader has no ``core`` re-export (fd-open-data-mcp
#: 0.5.65); read_range needs it so "source failed" never looks like "no data".
#: One documented exception, not a general licence to reach into fetch.*.
ALLOWED_LINES = frozenset({
    "from fd_open_data_mcp.fetch.dispatch import read_range_with_coverage as _read_range",
})


def test_no_direct_reach_into_fetch_internals():
    offenders = []
    for py in PKG.glob("*.py"):
        lines = [ln.strip() for ln in py.read_text().splitlines()
                 if ln.strip() not in ALLOWED_LINES]
        text = "\n".join(lines)
        for needle in FORBIDDEN:
            if needle in text:
                offenders.append(f"{py.name}: {needle}")
    assert not offenders, "reach into fetch internals instead of core: " + "; ".join(offenders)


def test_core_is_the_import_target():
    text = (PKG / "server.py").read_text()
    assert "from fd_open_data_mcp.core import read_cache" in text
    assert "from fd_open_data_mcp.fetch.dispatch import read_range_with_coverage" in text
