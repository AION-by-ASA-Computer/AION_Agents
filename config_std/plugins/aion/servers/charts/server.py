"""MCP server ``charts``: turns data the agent already has into a chart of chat-ui.

It has no data source of its own. ``render_chart`` checks the rows and returns
the payload that chat-ui (``session-charts``) and the PDF export draw natively.
"""

from fastmcp import FastMCP
from typing import Any, Optional

mcp = FastMCP("AION Charts Server")


@mcp.tool()
def render_chart(
    query: str,
    data: Optional[Any] = None,
    chart_kind: str = "line",
    x_key: str = "index",
    series_keys: Optional[Any] = None,
    stacked: bool = False,
    legend_off: bool = False,
    y_label: str = "",
) -> dict:
    """
    Create a chart for the current session. Displays data interactively in chat-ui (Recharts).

    Parameters:
    - query: Descriptive chart title.
    - data: Required. List (or JSON string) of flat records, one per point of the X axis.
    - chart_kind: Chart type: 'line' (comparison/time), 'area' (volumes), or 'bar' (distributions/bars).
    - x_key: Record key for the X axis (default: 'index').
    - series_keys: List or JSON string of columns to display (default: all except x_key).
    - stacked: If True, stack series (relevant for 'area' and 'bar').
    - legend_off: If True, hide the legend.
    - y_label: Y-axis label.
    """
    import json

    chart_kind_val = (chart_kind or "line").strip().lower()
    if chart_kind_val not in ("line", "area", "bar"):
        chart_kind_val = "line"

    parsed_data = None
    if data is not None:
        if isinstance(data, str):
            try:
                parsed_data = json.loads(data)
            except json.JSONDecodeError as e:
                return {"error": f"Invalid JSON string passed to 'data': {str(e)}"}
        else:
            parsed_data = data

    parsed_series_keys = None
    if series_keys is not None:
        if isinstance(series_keys, str):
            try:
                parsed_series_keys = json.loads(series_keys)
            except json.JSONDecodeError as e:
                return {
                    "error": f"Invalid JSON string passed to 'series_keys': {str(e)}"
                }
        else:
            parsed_series_keys = series_keys

    # Rows must be flat records holding the X value: chat-ui draws nothing otherwise.
    x = x_key or "index"
    if (
        not isinstance(parsed_data, list)
        or not parsed_data
        or not all(isinstance(row, dict) for row in parsed_data)
    ):
        return {
            "error": "'data' is required: a non-empty list of records, e.g. "
            '[{"index": "Jan", "Sales": 10}]. This tool only draws data you '
            "already have: collect it first."
        }
    if not any(x in row for row in parsed_data):
        return {
            "error": f"x_key '{x}' is not in the records. "
            f"Available keys: {', '.join(map(str, parsed_data[0]))}"
        }

    out = {
        "query": query,
        "data": parsed_data,
        "chart_kind": chart_kind_val,
        "x_key": x,
        "stacked": bool(stacked),
        "legend_off": bool(legend_off),
    }
    if y_label:
        out["y_label"] = y_label
    if parsed_series_keys:
        out["series_keys"] = list(parsed_series_keys)
    return out


if __name__ == "__main__":
    import asyncio
    import traceback
    from mcp.server.stdio import stdio_server

    async def main():
        try:
            async with stdio_server() as (read_stream, write_stream):
                await mcp._mcp_server.run(
                    read_stream,
                    write_stream,
                    mcp._mcp_server.create_initialization_options(),
                )
        except Exception as e:
            with open("data/mcp_debug.log", "a") as f:
                f.write(f"\n--- CHARTS SERVER CRASH ---\n{traceback.format_exc()}\n")
            raise e

    asyncio.run(main())
