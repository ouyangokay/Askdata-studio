"""Validated, read-only finance snapshots for the dashboard APIs.

No order-date fallback and no writes to the demo directory. All finance rows
are read using the existing DuckDB connection, without the query UI's row cap.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, localcontext
from pathlib import Path

import duckdb

from .duckdb_engine import DuckDbEngine
from ..demo_data_lifecycle import require_ready_dataset


BUSINESS_TIMEZONE = timezone(timedelta(hours=8))
TIMEZONE_NAME = "Asia/Shanghai"
DATABASE = "askdata_mock"
SUCCESS = "success"
VALID_STATUSES = frozenset({SUCCESS, "pending", "failed", "cancelled"})
MAX_MINOR_AMOUNT = 2**63 - 1


class DashboardDataError(Exception):
    """Required finance data is missing or fails integrity checks."""


@dataclass(frozen=True)
class CashflowEvent:
    occurred_at: datetime
    region: str
    customer_level: str
    payment_minor: int
    refund_minor: int


@dataclass(frozen=True)
class FinanceSnapshot:
    events: tuple[CashflowEvent, ...]
    targets: dict[tuple[str, str], int]
    data_version: str


class DashboardRepository:
    COLUMNS = {
        "payment_events": ("payment_id", "order_id", "paid_at", "amount_minor", "status", "region_snapshot", "customer_level_snapshot"),
        "refund_events": ("refund_id", "payment_id", "refunded_at", "amount_minor", "status"),
        "sales_targets": ("target_month", "region", "target_amount"),
    }

    def __init__(self, engine: DuckDbEngine | None = None, *, require_manifest: bool = True) -> None:
        self.engine = engine or DuckDbEngine()
        self.require_manifest = require_manifest

    def load(self) -> FinanceSnapshot:
        folder = self.engine.database_root / DATABASE
        paths = [folder / f"{table}.csv" for table in self.COLUMNS]
        try:
            if self.require_manifest:
                require_ready_dataset(folder)
            before = self._signature(paths)
            with self.engine.connect(DATABASE) as connection:
                tables = {}
                for table, columns in self.COLUMNS.items():
                    # Column names are constants; file paths are bound parameters.
                    # Keep raw numeric strings so inference cannot round cents.
                    cursor = connection.execute(
                        f"SELECT {', '.join(columns)} FROM read_csv(?, header = true, all_varchar = true, strict_mode = true)",
                        [str(folder / f"{table}.csv")],
                    )
                    tables[table] = [dict(zip(columns, row)) for row in cursor.fetchall()]
                snapshot = self.validate_tables(tables, before)
                # Read the identical typed semantic relation used by AskData.
                # Bound status and no fetchmany cap preserve every event.
                rows = connection.execute(
                    "SELECT occurred_at::VARCHAR, region, customer_level, "
                    "SUM(payment_minor)::HUGEINT, SUM(refund_minor)::HUGEINT "
                    "FROM cashflow_events WHERE event_type IN (?, ?) "
                    "GROUP BY occurred_at, region, customer_level "
                    "ORDER BY occurred_at, region, customer_level",
                    ["payment", "refund"],
                ).fetchall()
                snapshot = FinanceSnapshot(tuple(
                    CashflowEvent(datetime.fromisoformat(at).astimezone(BUSINESS_TIMEZONE), region, level, paid, refunded)
                    for at, region, level, paid, refunded in rows
                ), snapshot.targets, snapshot.data_version)
            if self._signature(paths) != before:
                raise ValueError("读取期间数据发生变化")
            return snapshot
        except (OSError, ValueError, OverflowError, InvalidOperation, duckdb.Error) as error:
            # Do not expose filesystem paths or database exception details.
            raise DashboardDataError(
                "经营数据不可用：请检查演示数据版本、完成标记以及 payment_events.csv、refund_events.csv、sales_targets.csv，"
                "并校验必要字段、流水唯一性、支付关联及金额；旧版或残缺目录请停服检查或显式重置。订单日期不能替代支付时间。"
            ) from error

    @staticmethod
    def _signature(paths: list[Path]) -> str:
        values = []
        for path in paths:
            info = path.stat()
            values.append(f"{path.name}:{info.st_size}:{info.st_mtime_ns}")
        return hashlib.sha256("|".join(values).encode()).hexdigest()[:16]

    @staticmethod
    def _row_label(row: dict) -> str:
        if "refund_id" in row:
            return f"refund_events refund_id={row.get('refund_id')!r}"
        if "target_month" in row:
            return f"sales_targets month={row.get('target_month')!r} region={row.get('region')!r}"
        return f"payment_events payment_id={row.get('payment_id')!r}"

    @staticmethod
    def _text(row: dict, column: str) -> str:
        value = row.get(column)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{DashboardRepository._row_label(row)}: 缺少 {column}")
        return value.strip()

    @classmethod
    def _status(cls, row: dict) -> str:
        value = cls._text(row, "status")
        if value not in VALID_STATUSES:
            raise ValueError(f"{cls._row_label(row)}: 流水状态未知")
        return value

    @classmethod
    def _minor(cls, row: dict) -> int:
        value = cls._text(row, "amount_minor")
        if not re.fullmatch(r"[0-9]+", value):
            raise ValueError(f"{cls._row_label(row)}: 流水金额必须是整数分")
        amount = int(value)
        if not 0 < amount <= MAX_MINOR_AMOUNT:
            raise ValueError(f"{cls._row_label(row)}: 流水金额超出有效范围")
        return amount

    @classmethod
    def _timestamp(cls, row: dict, column: str) -> datetime:
        try:
            value = datetime.fromisoformat(cls._text(row, column).replace("Z", "+00:00"))
        except ValueError as error:
            raise ValueError(f"{cls._row_label(row)}: {column} 时间格式无效") from error
        if value.tzinfo is None:
            raise ValueError(f"{cls._row_label(row)}: 流水日期必须含时区")
        return value.astimezone(BUSINESS_TIMEZONE)

    @classmethod
    def validate_tables(cls, tables: dict[str, list[dict]], version: str = "validation") -> FinanceSnapshot:
        """Validate raw string rows before writing fixtures or serving a report."""
        events: list[CashflowEvent] = []
        payments: dict[str, tuple[str, int, datetime, str, str]] = {}
        for row in tables["payment_events"]:
            key = cls._text(row, "payment_id")
            cls._text(row, "order_id")
            if key in payments:
                raise ValueError(f"{cls._row_label(row)}: 重复支付编号")
            status = cls._status(row)
            amount = cls._minor(row)
            occurred_at = cls._timestamp(row, "paid_at")
            region = cls._text(row, "region_snapshot")
            level = cls._text(row, "customer_level_snapshot")
            payments[key] = status, amount, occurred_at, region, level
            if status == SUCCESS:
                events.append(CashflowEvent(occurred_at, region, level, amount, 0))

        refund_ids: set[str] = set()
        refund_totals: dict[str, int] = {}
        for row in tables["refund_events"]:
            key = cls._text(row, "refund_id")
            payment_id = cls._text(row, "payment_id")
            if key in refund_ids or payment_id not in payments:
                raise ValueError(f"{cls._row_label(row)}: 重复退款编号或原支付 {payment_id!r} 不存在")
            refund_ids.add(key)
            status = cls._status(row)
            amount = cls._minor(row)
            occurred_at = cls._timestamp(row, "refunded_at")
            paid_status, paid_amount, paid_at, region, level = payments[payment_id]
            if occurred_at < paid_at:
                raise ValueError(f"{cls._row_label(row)}: 退款早于原支付 {payment_id!r}")
            if status == SUCCESS:
                refund_totals[payment_id] = refund_totals.get(payment_id, 0) + amount
                if paid_status != SUCCESS or refund_totals[payment_id] > paid_amount:
                    raise ValueError(f"{cls._row_label(row)}: 累计成功退款超过原成功支付 {payment_id!r}")
                events.append(CashflowEvent(occurred_at, region, level, 0, amount))

        targets: dict[tuple[str, str], int] = {}
        for row in tables["sales_targets"]:
            month = cls._text(row, "target_month")
            if not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month):
                raise ValueError(f"{cls._row_label(row)}: 目标月份无效")
            try:
                date.fromisoformat(month + "-01")
            except ValueError as error:
                raise ValueError(f"{cls._row_label(row)}: 目标月份无效") from error
            key = month, cls._text(row, "region")
            if key in targets:
                raise ValueError(f"{cls._row_label(row)}: 同地区同月份目标重复")
            with localcontext() as context:
                context.prec = 50
                try:
                    amount = Decimal(cls._text(row, "target_amount")) * 100
                except InvalidOperation as error:
                    raise ValueError(f"{cls._row_label(row)}: 目标金额无效") from error
                if not amount.is_finite() or abs(amount) > MAX_MINOR_AMOUNT or amount != amount.to_integral_value():
                    raise ValueError(f"{cls._row_label(row)}: 目标金额无效")
                # Zero/negative goals are reported as invalid targets, not zero rates.
                targets[key] = int(amount)
        return FinanceSnapshot(tuple(events), targets, f"cashflow-csv-v1-{version}")
