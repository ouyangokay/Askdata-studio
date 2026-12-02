from __future__ import annotations

import csv
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .config import BASE_DIR
from .demo_data_lifecycle import create_demo_data
from .demo_data_validation import validate_demo_data
from .querying.dashboard_repository import BUSINESS_TIMEZONE


REGIONS = ["华东", "华南", "华北", "西南"]
CUSTOMER_LEVELS = ["战略客户", "重点客户", "普通客户"]
CATEGORIES = ["数据产品", "企业服务", "智能硬件", "安全服务"]


def seed_demo_data(
    seed: int = 20260815,
    database_dir: Path | None = None,
    *,
    reference_date: date | None = None,
) -> dict[str, int]:
    """Create a versioned dataset only in a new directory; never overwrite."""
    folder = database_dir or BASE_DIR / "data" / "databases" / "askdata_mock"
    return create_demo_data(folder, seed=seed, reference_date=reference_date)


def _generate_demo_csvs(
    seed: int = 20260815,
    database_dir: Path | None = None,
    *,
    reference_date: date | None = None,
) -> dict[str, int]:
    """Generate demo CSVs, reproducible with a fixed seed and business date.

    Legacy rows remain intact. New finance orders/events cover the reference
    month and its three predecessors; no payment dates are inferred from old
    order dates. Called only in the lifecycle manager's staging directory.
    """
    reference_date = reference_date or datetime.now(BUSINESS_TIMEZONE).date()
    if not isinstance(reference_date, date) or isinstance(reference_date, datetime):
        raise ValueError("reference_date 必须为 date")
    month_starts = [_month_start(reference_date, offset) for offset in range(-3, 1)]
    randomizer = random.Random(seed)
    folder = database_dir or BASE_DIR / "data" / "databases" / "askdata_mock"
    customers = _customers(randomizer)
    products = _products()
    current_orders = _orders(
        randomizer,
        start_id=10_001,
        count=240,
        start_date=date(2026, 8, 1),
        day_span=31,
        customers=customers,
        products=products,
    )
    history_orders = _orders(
        randomizer,
        start_id=20_001,
        count=480,
        start_date=date(2026, 6, 1),
        day_span=61,
        customers=customers,
        products=products,
    )

    sales_targets = [
        (1, "2026-07", "华东", 1_900_000, "林晓"),
        (2, "2026-07", "华南", 1_550_000, "周岚"),
        (3, "2026-07", "华北", 1_350_000, "宋言"),
        (4, "2026-07", "西南", 1_100_000, "陈川"),
        (5, "2026-08", "华东", 2_200_000, "林晓"),
        (6, "2026-08", "华南", 1_800_000, "周岚"),
        (7, "2026-08", "华北", 1_600_000, "宋言"),
        (8, "2026-08", "西南", 1_300_000, "陈川"),
    ]

    # A separate RNG prevents new financial fixtures changing any legacy row.
    finance = _finance_data(random.Random(seed ^ 0xCA5F10), reference_date, month_starts, products)
    customers.extend(finance["customers"])
    current_orders.extend(finance["orders_current"])
    history_orders.extend(finance["orders_history"])
    seen_targets = {(row[1], row[2]) for row in sales_targets}
    for row in finance["sales_targets"]:
        if (row[1], row[2]) not in seen_targets:
            sales_targets.append((len(sales_targets) + 1, *row[1:]))
            seen_targets.add((row[1], row[2]))
    # Values/columns from legacy targets are retained; the added column makes
    # the generated dataset's net-receipts goal explicit and machine-readable.
    sales_targets = [(*row, "net_cash_receipts") for row in sales_targets]
    order_columns = [
        "order_id", "region", "category", "order_amount", "paid_amount",
        "status", "order_date", "customer_id", "product_id",
    ]
    tables = {
        "customers": (["customer_id", "customer_name", "customer_level", "region"], customers),
        "products": (["product_id", "product_name", "category"], products),
        "orders_current": (order_columns, current_orders),
        "orders_history": (order_columns, history_orders),
        "sales_targets": (["target_id", "target_month", "region", "target_amount", "owner_name", "target_metric"], sales_targets),
        "payment_events": (["payment_id", "order_id", "paid_at", "amount_minor", "status", "region_snapshot", "customer_level_snapshot"], finance["payment_events"]),
        "refund_events": (["refund_id", "payment_id", "refunded_at", "amount_minor", "status"], finance["refund_events"]),
    }
    validate_demo_data({
        name: [dict(zip(columns, map(str, row))) for row in rows]
        for name, (columns, rows) in tables.items()
    })
    # Contract errors are caught in memory before creating or writing files.
    folder.mkdir(parents=True, exist_ok=True)
    for name, (columns, rows) in tables.items():
        _write_csv(folder / f"{name}.csv", columns, rows)
    return {name: len(rows) for name, (_, rows) in tables.items()}


def _month_start(reference: date, offset: int) -> date:
    month_index = reference.year * 12 + reference.month - 1 + offset
    year, month = divmod(month_index, 12)
    return date(year, month + 1, 1)


def _finance_data(randomizer: random.Random, reference: date, starts: list[date], products: list[tuple]) -> dict[str, list[tuple]]:
    """Append-only relative-date fixtures, with explicit immutable snapshots.

    Customer profiles show their current upgraded/transferred state. Older
    payments retain the previous level and original order region. A different
    region receives a cross-month partial refund in each later month, ensuring
    at least one completed month has negative net receipts even at month start.
    """
    output: dict[str, list[tuple]] = {name: [] for name in ["customers", "orders_current", "orders_history", "payment_events", "refund_events", "sales_targets"]}
    for index, region in enumerate(REGIONS):
        output["customers"].append((501 + index, f"回款演示客户-{region}", "战略客户", REGIONS[(index + 1) % len(REGIONS)]))

    def timestamp(day: date, hour: int = 10) -> str:
        return datetime.combine(day, time(hour), BUSINESS_TIMEZONE).isoformat()

    def add_payment(day: date, region_index: int, amount_minor: int, order_day: date) -> str:
        order_id = 30001 + len(output["payment_events"])
        payment_id = f"pay_{order_id}"
        product_id, _, category = products[region_index % len(products)]
        amount = f"{amount_minor // 100}.{amount_minor % 100:02d}"
        region = REGIONS[region_index]
        level = "战略客户" if day >= starts[-1] else "普通客户"
        table = "orders_current" if day >= starts[-1] else "orders_history"
        output[table].append((order_id, region, category, amount, amount, "已支付", order_day.isoformat(), 501 + region_index, product_id))
        output["payment_events"].append((payment_id, order_id, timestamp(day), amount_minor, "success", region, level))
        return payment_id

    for start in starts:
        last_day = (_month_start(start, 1) - timedelta(days=1))
        limit = min(last_day, reference)
        for region_index, region in enumerate(REGIONS):
            for day_number in (1, 8, 15, 22, 28):
                if day_number > limit.day:
                    continue
                paid_day = start.replace(day=day_number)
                # Explicitly create some orders before a month boundary, paid
                # in the next month, rather than renaming old order dates.
                order_day = paid_day - timedelta(days=1)
                add_payment(paid_day, region_index, randomizer.randint(500_000, 2_000_000), order_day)
            if region != "西南":
                output["sales_targets"].append((0, start.strftime("%Y-%m"), region, 1_000_000, ["林晓", "周岚", "宋言"][region_index]))

    for index in range(1, len(starts)):
        start = starts[index]
        paid_day = start - timedelta(days=1)
        payment_id = add_payment(paid_day, index - 1, 30_000_000, paid_day - timedelta(days=3))
        for offset, amount in [(0, 10_000_000), (1, 15_000_000)]:
            refunded_day = start + timedelta(days=offset)
            if refunded_day <= reference:
                output["refund_events"].append((f"refund_{payment_id}_{offset + 1}", payment_id, timestamp(refunded_day, 12), amount, "success"))
    return output


def _write_csv(path: Path, columns: list[str], rows: list[tuple]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(columns)
        writer.writerows(rows)


def _customers(randomizer: random.Random) -> list[tuple[int, str, str, str]]:
    prefixes = [
        "远景", "云帆", "星河", "海岳", "北辰", "南岭", "新程", "华耀", "澄明", "启元",
        "锐达", "安澜", "青禾", "鼎盛", "卓远", "同创", "恒信", "博源", "嘉禾", "光启",
        "飞鸿", "中科", "朗新", "合众", "德润", "天成", "金石", "智联", "融通", "万象",
    ]
    suffixes = ["科技", "数据", "制造", "零售", "网络", "集团"]
    output = []
    for index, prefix in enumerate(prefixes, 101):
        level = randomizer.choices(CUSTOMER_LEVELS, weights=[2, 4, 6], k=1)[0]
        region = REGIONS[(index - 101) % len(REGIONS)]
        output.append((index, f"{prefix}{randomizer.choice(suffixes)}", level, region))
    return output


def _products() -> list[tuple[int, str, str]]:
    names = [
        ("智能分析平台", "数据产品"),
        ("实时指标中心", "数据产品"),
        ("经营驾驶舱", "数据产品"),
        ("企业协同套件", "企业服务"),
        ("客户运营服务", "企业服务"),
        ("数据治理咨询", "企业服务"),
        ("边缘计算终端", "智能硬件"),
        ("智能采集网关", "智能硬件"),
        ("工业传感套件", "智能硬件"),
        ("零信任接入", "安全服务"),
        ("数据脱敏服务", "安全服务"),
        ("安全审计平台", "安全服务"),
    ]
    return [(index, name, category) for index, (name, category) in enumerate(names, 101)]


def _orders(
    randomizer: random.Random,
    *,
    start_id: int,
    count: int,
    start_date: date,
    day_span: int,
    customers: list[tuple[int, str, str, str]],
    products: list[tuple[int, str, str]],
) -> list[tuple]:
    output = []
    for offset in range(count):
        customer_id, _, customer_level, region = randomizer.choice(customers)
        product_id, _, category = randomizer.choice(products)
        level_multiplier = {"战略客户": 1.8, "重点客户": 1.25, "普通客户": 0.8}[customer_level]
        order_amount = randomizer.uniform(8_000, 120_000) * level_multiplier
        if offset and offset % 79 == 0:
            order_amount *= 3.5
        status = randomizer.choices(
            ["已支付", "已取消", "已退款"], weights=[84, 9, 7], k=1
        )[0]
        paid_amount = (
            order_amount * randomizer.uniform(0.86, 1.0) if status == "已支付" else 0
        )
        order_date = start_date + timedelta(days=randomizer.randrange(day_span))
        output.append(
            (
                start_id + offset,
                region,
                category,
                round(order_amount, 2),
                round(paid_amount, 2),
                status,
                order_date.isoformat(),
                customer_id,
                product_id,
            )
        )
    return output
