"""Cross-table validation for generated demo CSVs, before any file is written."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from .querying.dashboard_repository import BUSINESS_TIMEZONE, DashboardRepository


def _index(rows: list[dict], table: str, key: str) -> dict[str, dict]:
    output = {}
    for number, row in enumerate(rows, start=2):
        value = row.get(key)
        if not value or value in output:
            raise ValueError(f"{table} 行 {number}: {key}={value!r} 缺失或重复")
        output[value] = row
    return output


def validate_demo_data(tables: dict[str, list[dict[str, str]]]) -> None:
    """Reject bad keys, amounts, order links and immutable region snapshots.

    Customer profile regions/levels may differ from a historical payment's
    snapshots: transfers and upgrades must not rewrite financial attribution.
    """
    required = {"customers", "products", "orders_current", "orders_history", *DashboardRepository.COLUMNS}
    missing = required - tables.keys()
    if missing:
        raise ValueError(f"缺少演示数据表：{', '.join(sorted(missing))}")
    DashboardRepository.validate_tables(tables)
    customers = _index(tables["customers"], "customers", "customer_id")
    products = _index(tables["products"], "products", "product_id")
    orders = _index(tables["orders_current"] + tables["orders_history"], "orders_current/orders_history", "order_id")
    for key, order in orders.items():
        if order.get("customer_id") not in customers or order.get("product_id") not in products:
            raise ValueError(f"orders order_id={key!r}: 客户或商品不存在")
    paid_totals: dict[str, int] = defaultdict(int)
    for payment in tables["payment_events"]:
        label = f"payment_events payment_id={payment['payment_id']!r}"
        order_id = payment["order_id"]
        order = orders.get(order_id)
        if order is None:
            raise ValueError(f"{label}: order_id={order_id!r} 不存在")
        if payment["region_snapshot"] != order.get("region"):
            raise ValueError(f"{label}: 地区快照与原订单地区不一致")
        try:
            order_date = date.fromisoformat(order["order_date"])
        except (KeyError, ValueError) as error:
            raise ValueError(f"{label}: 原订单日期无效") from error
        paid_date = datetime.fromisoformat(payment["paid_at"].replace("Z", "+00:00")).astimezone(BUSINESS_TIMEZONE).date()
        if paid_date < order_date:
            raise ValueError(f"{label}: 支付日期早于原订单日期")
        if payment["status"] == "success":
            paid_totals[order_id] += int(payment["amount_minor"])
    for order_id, amount in paid_totals.items():
        try:
            expected = Decimal(orders[order_id]["paid_amount"]) * 100
        except (KeyError, InvalidOperation) as error:
            raise ValueError(f"payment_events order_id={order_id!r}: 原订单实付金额无效") from error
        if not expected.is_finite() or expected != amount:
            raise ValueError(f"payment_events order_id={order_id!r}: 支付合计与原订单实付金额不一致")
    for row in tables["sales_targets"]:
        if row.get("target_metric") != "net_cash_receipts":
            raise ValueError(f"sales_targets month={row.get('target_month')!r} region={row.get('region')!r}: 必须声明净回款目标口径")
