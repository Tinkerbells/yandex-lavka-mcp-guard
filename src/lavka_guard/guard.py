"""The Lavka MCP as OpenBot sees it: everything upstream, plus an approval gate.

Upstream ships ``checkout_preview`` and ``confirm_order(confirmed_total)`` and
enforces that the confirmed total equals the previewed one and that the live
cart did not drift. An agent can satisfy both by itself, so this module replaces
``confirm_order`` with one that also needs an approval written by a human at a
terminal in this container (``lavka-approve``).
"""

from __future__ import annotations

import time
from typing import Any

import yandex_lavka_mcp.server as upstream

from . import approvals, branding, upstream_fixes

# Both CSRF headers the current frontend sends; upstream 0.1.6 gets 401 without it.
upstream_fixes.apply()

mcp = upstream.mcp
branding.apply_icon(mcp)

# The one charging tool must be ours; a rename upstream would silently leave the
# unguarded tool in place, so fail at import instead.
mcp.remove_tool("confirm_order")


def _refuse(error: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": error, **extra}


@mcp.tool()
async def confirm_order(confirmed_total: float) -> dict[str, Any]:
    """Place the order and charge the card. Needs a human approval first.

    Flow: checkout_preview -> show the user the total -> the user runs
    `lavka-approve` in this container on the host (it shows the live cart and
    asks yes/no) -> call this with the previewed total.

    The order is refused unless: a preview was run in the last few minutes,
    confirmed_total equals it, the live cart still matches the previewed cart
    (same version and total), and an unexpired human approval exists for that
    same total and cart version. An approval is single use, so a refused or
    failed charge needs a new one.

    Returns the order id and payment_status. "wait_user_action" means the bank
    requires 3-D Secure — give the user redirect_url to finish paying.
    cancel_order cancels.
    """
    preview = upstream._LAST_PREVIEW
    if not preview:
        return _refuse(
            "No fresh checkout preview. Run checkout_preview first, show the user "
            "the total, and only then ask for approval."
        )
    age = time.time() - float(preview.get("_ts") or 0)
    if age > upstream._PREVIEW_TTL_SECONDS:
        preview.clear()
        return _refuse(
            f"The checkout preview is stale (older than {upstream._PREVIEW_TTL_SECONDS}s). "
            "Re-run checkout_preview and confirm again."
        )
    preview_total = preview.get("total")
    if preview_total is None:
        return _refuse("Preview had no total; re-run checkout_preview.")
    if abs(float(confirmed_total) - float(preview_total)) > upstream._PRICE_TOLERANCE:
        return _refuse(
            f"Confirmed total {confirmed_total} does not match the previewed total "
            f"{preview_total}. Re-run checkout_preview and confirm the current amount."
        )

    approval = approvals.consume(confirmed_total, preview.get("cart_version"))
    if approval is None:
        waiting = approvals.pending()
        hint = (
            f"There is an approval for {waiting[0]['total']:.2f} (cart version "
            f"{waiting[0].get('cart_version')}), which does not match this cart. "
            if waiting
            else ""
        )
        return _refuse(
            "Nothing was charged: this order has no human approval. " + hint +
            "Ask the user to confirm in a terminal on the OpenBot server: "
            "`cd /opt/homelab/openbot && sudo docker compose exec lavka-mcp lavka-approve` "
            "(it shows the live cart and total and asks yes/no), then call "
            "confirm_order again with the previewed total. Do not place the order "
            "without that yes.",
            requires_human_approval=True,
        )

    result = await upstream.confirm_order(float(confirmed_total))
    if isinstance(result, dict):
        result["approved_total"] = approval["total"]
        result["approved_cart_version"] = approval.get("cart_version")
    return result


@mcp.tool()
def order_approval_status() -> dict[str, Any]:
    """Whether a human approval for a charge is waiting right now. Read-only.

    Use it before asking the user to approve: when an approval is waiting, show
    its total and cart version and go straight to confirm_order.
    """
    items = approvals.pending()
    preview = upstream._LAST_PREVIEW
    return {
        "ok": True,
        "approvals": [
            {
                "total": item["total"],
                "cart_version": item.get("cart_version"),
                "expires_in_seconds": round(float(item["expires_at"]) - time.time()),
            }
            for item in items
        ],
        "preview": (
            {
                "total": preview.get("total"),
                "cart_version": preview.get("cart_version"),
                "age_seconds": round(time.time() - float(preview.get("_ts") or 0)),
            }
            if preview
            else None
        ),
    }
