"""Server icon, so the app list shows a Lavka mark instead of a generic plug.

The icon rides in the MCP ``initialize`` result (``serverInfo.icons``, spec
2025-06-18), which is the only way to brand a custom MCP server: OpenBot's
Marketplace has no icon field for "Add custom" servers. A data URI keeps the
client from needing network access to this host.
"""

from __future__ import annotations

import base64

from mcp.types import Icon

# 64×64 rounded square, Lavka red, white «Л».
_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">'
    '<rect width="64" height="64" rx="14" fill="#FF3D50"/>'
    '<path d="M14 48 L22 16 H48 V48 H40 V24 H27 L20 48 Z" fill="#ffffff"/>'
    "</svg>"
)

LAVKA_ICON = "data:image/svg+xml;base64," + base64.b64encode(_SVG.encode()).decode()


def apply_icon(mcp) -> None:
    """``mcp`` is the FastMCP instance; icons are read when initialize runs."""
    mcp._mcp_server.icons = [Icon(src=LAVKA_ICON, mimeType="image/svg+xml", sizes=["any"])]
