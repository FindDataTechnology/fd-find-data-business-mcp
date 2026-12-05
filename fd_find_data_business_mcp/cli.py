import click

from . import __version__


@click.group()
@click.version_option(__version__)
def cli():
    """fd-find-data-business-mcp — internal data adapters for FindData's unified MCP surface.

    This package no longer runs an MCP server. It provides adapter functions
    (yearbook, WB, GTA, city panel, legal, firms, DAAS) that the unified
    fd-open-data-mcp surface calls via its `read(kind, identity, filters)` tool.
    """


@cli.command()
def version():
    """Show version and available adapters."""
    click.echo(f"fd-find-data-business-mcp {__version__}")
    click.echo("Available adapters:")
    click.echo("  - yearbook_read, yearbook_search_indicators, yearbook_regions")
    click.echo("  - wb_read, wb_search_indicators")
    click.echo("  - city_read, city_search_variables")
    click.echo("  - gta_read, gta_search_variables")
    click.echo("  - law_search, law_read (deprecated: use fd-legal-search-mcp)")
    click.echo("  - legal_docs_search, legal_docs_read (deprecated)")
    click.echo("  - guide_cases_search, guide_cases_read (deprecated)")
    click.echo("  - wenshu_search, wenshu_read (deprecated)")
    click.echo("  - ia35_company_search, ia35_reg_counts_read")
    click.echo("  - daas_list_sources, daas_search_functions, ...")
    click.echo("  - registry_coverage")
    click.echo("  - series_router.read_series (unified registry identity -> canonical rows)")


if __name__ == "__main__":
    cli()