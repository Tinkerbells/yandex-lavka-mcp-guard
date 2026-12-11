"""``lavka-approve``: the human half of an order.

Run inside the MCP container with a terminal:

    sudo docker compose exec lavka-mcp lavka-approve

It reads the live cart from Lavka, prints what would be ordered and the total,
and only on an explicit yes writes a short-lived approval that ``confirm_order``
can consume once.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from typing import Any

from yandex_lavka_mcp.client import LavkaClient
from yandex_lavka_mcp.config import load_config
from yandex_lavka_mcp.errors import LavkaError

from . import approvals, upstream_fixes

# The CLI builds its own client, so the CSRF/cart fixes must be applied here too.
upstream_fixes.apply()


def _money(value: Any) -> str:
    try:
        return f"{float(value):.2f}"
    except (TypeError, ValueError):
        return "—"


def _print_summary(summary: dict[str, Any]) -> None:
    address = summary.get("address") or {}
    if isinstance(address, dict) and address:
        place = ", ".join(
            str(address.get(key) or "").strip() for key in ("city", "street", "house", "flat")
        ).strip(", ")
        print(f"Адрес: {place or '—'}")
    for item in summary.get("items") or []:
        print(
            f"  {item.get('quantity')} × {item.get('title')} "
            f"({item.get('quantity_label') or ''}) — {_money(item.get('price'))}"
        )
    print(f"Позиций: {summary.get('item_count')}")
    print(f"Товары:  {_money(summary.get('subtotal'))}")
    print(f"Скидка:  {_money(summary.get('discount'))}")
    print(f"Доставка:{_money(summary.get('delivery_fee')).rjust(8)}")
    print(f"ИТОГО:   {_money(summary.get('total'))}")
    payment = summary.get("payment_method") or {}
    if isinstance(payment, dict) and payment:
        print(f"Карта:   {payment.get('label') or payment.get('id')} ({payment.get('bank') or '—'})")
    if summary.get("eta"):
        print(f"Доставка через: {summary.get('eta')}")
    if summary.get("warning"):
        print(f"ВНИМАНИЕ: {summary['warning']}")
    if summary.get("available_for_checkout") is False:
        print("ВНИМАНИЕ: корзина не оформляется — заказ будет отклонён.")


async def _summary() -> dict[str, Any]:
    config = load_config()
    if not config.is_authenticated():
        raise LavkaError("Нет сессии Яндекса: заполните config.json (см. README).")
    if not config.location.is_set():
        raise LavkaError("Не задан адрес доставки: задайте его через set_delivery_address.")
    async with LavkaClient(config) as client:
        return await client.checkout_preview()


def _show(summary: dict[str, Any]) -> None:
    _print_summary(summary)


def main() -> int:
    parser = argparse.ArgumentParser(description="Подтвердить заказ Яндекс Лавки для агента.")
    parser.add_argument("--ttl", type=float, default=approvals.DEFAULT_TTL_SECONDS,
                        help="Сколько секунд действует подтверждение (по умолчанию 300).")
    parser.add_argument("--show", action="store_true", help="Только показать корзину и итог.")
    args = parser.parse_args()

    try:
        summary = asyncio.run(_summary())
    except LavkaError as exc:
        print(f"Ошибка: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - the session can fail in many ways
        print(f"Ошибка обращения к Лавке: {exc}", file=sys.stderr)
        return 1

    _show(summary)
    if args.show:
        return 0
    if not summary.get("items"):
        print("\nКорзина пуста — подтверждать нечего.", file=sys.stderr)
        return 1
    if summary.get("available_for_checkout") is False:
        print("\nКорзина не оформляется — уберите недоступные товары.", file=sys.stderr)
        return 1

    print("\nОформить этот заказ на указанную сумму? [y/N] ", end="", flush=True)
    if not sys.stdin.isatty():
        print("\nНужен терминал: запустите через `docker compose exec lavka-mcp lavka-approve`.",
              file=sys.stderr)
        return 1
    answer = sys.stdin.readline().strip().lower()
    if answer not in ("y", "yes", "д", "да"):
        print("Отменено, ничего не записано.")
        return 1

    item = approvals.grant(
        summary.get("total") or 0.0,
        summary.get("cart_version"),
        ttl=args.ttl,
        summary={
            "items": [
                {"title": i.get("title"), "quantity": i.get("quantity")}
                for i in summary.get("items") or []
            ],
            "address": summary.get("address"),
            "payment": (summary.get("payment_method") or {}).get("label"),
        },
    )
    print(
        f"\nПодтверждено: {_money(item['total'])} (версия корзины {item.get('cart_version')}), "
        f"действует {int(item['expires_at'] - time.time())} с.\n"
        "Теперь скажите агенту подтвердить заказ — он сможет списать ровно эту сумму один раз."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
