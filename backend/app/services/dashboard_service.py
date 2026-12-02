"""Fixed dashboard metrics. No LLM, write side effects, or query row limit."""
from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP, localcontext
from fractions import Fraction
from typing import Callable

from ..querying.dashboard_repository import (
    BUSINESS_TIMEZONE,
    TIMEZONE_NAME,
    CashflowEvent,
    DashboardRepository,
    FinanceSnapshot,
)


class DashboardMonthError(ValueError):
    """A well-formed month outside the supported query range."""


class DashboardRegionError(LookupError):
    pass


def money(minor: int | Fraction) -> str:
    """Convert integer/fractional cents to a yuan string, rounding only here."""
    fraction = Fraction(minor)
    with localcontext() as context:
        context.prec = 50
        yuan = Decimal(fraction.numerator) / fraction.denominator / 100
        return format(yuan.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")


@dataclass(frozen=True)
class Period:
    month: str
    start: datetime
    end: datetime
    days: int
    elapsed: int

    @property
    def time_progress(self) -> Fraction:
        return Fraction(self.elapsed * 100, self.days)

    @property
    def remaining_days(self) -> int:
        return self.days - self.elapsed

    def meta(self, now: datetime, version: str) -> dict:
        return {
            "month": self.month,
            "period_start": self.start.isoformat(),
            "period_end_exclusive": self.end.isoformat(),
            "data_through": (self.end.date() - timedelta(days=1)).isoformat() if self.elapsed else None,
            "generated_at": now.isoformat(),
            "timezone": TIMEZONE_NAME,
            "is_demo": True,
            "data_version": version,
        }


@dataclass
class Totals:
    paid: int = 0
    refunded: int = 0

    @property
    def net(self) -> int:
        return self.paid - self.refunded

    def add(self, event: CashflowEvent) -> None:
        self.paid += event.payment_minor
        self.refunded += event.refund_minor

    def payload(self) -> dict:
        return {
            "net_amount": money(self.net),
            "payment_amount": money(self.paid),
            "refund_amount": money(self.refunded),
        }


class DashboardService:
    def __init__(
        self,
        repository: DashboardRepository | None = None,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.repository = repository or DashboardRepository()
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def _now(self) -> datetime:
        return self.clock().astimezone(BUSINESS_TIMEZONE)

    @staticmethod
    def _default_month(today: date) -> str:
        effective_day = today - timedelta(days=1) if today.day == 1 else today
        return effective_day.strftime("%Y-%m")

    @classmethod
    def _months(cls, snapshot: FinanceSnapshot, today: date) -> list[str]:
        current = today.strftime("%Y-%m")
        months = {event.occurred_at.strftime("%Y-%m") for event in snapshot.events}
        months.update(month for month, _ in snapshot.targets)
        months.update({current, cls._default_month(today)})
        return sorted((month for month in months if month <= current), reverse=True)

    def options(self) -> dict:
        now = self._now()
        snapshot = self.repository.load()
        return {
            "business_date": now.date().isoformat(),
            "timezone": TIMEZONE_NAME,
            "default_month": self._default_month(now.date()),
            "available_months": self._months(snapshot, now.date()),
            "is_demo": True,
            "data_version": snapshot.data_version,
            "data_status": "ready",
        }

    def _snapshot(self, month: str) -> tuple[datetime, FinanceSnapshot, Period]:
        now = self._now()
        first = date.fromisoformat(month + "-01")
        if month > now.strftime("%Y-%m"):
            raise DashboardMonthError("不支持查询未来月份")
        snapshot = self.repository.load()
        if month not in self._months(snapshot, now.date()):
            raise DashboardMonthError("该月份不在可用范围内")
        days = calendar.monthrange(first.year, first.month)[1]
        # Avoid constructing year 10000 when querying December 9999.
        if month == now.strftime("%Y-%m"):
            end = now.date()
        else:
            end = first + timedelta(days=days)
        period = Period(
            month, datetime.combine(first, time(), BUSINESS_TIMEZONE),
            datetime.combine(end, time(), BUSINESS_TIMEZONE), days, (end - first).days,
        )
        return now, snapshot, period

    @staticmethod
    def _selected(snapshot: FinanceSnapshot, period: Period) -> tuple[list[CashflowEvent], dict[str, int], list[str]]:
        # Refunds are already separate events linked to all original payments,
        # so a refund in this month never requires its payment to be in it.
        events = [event for event in snapshot.events if period.start <= event.occurred_at < period.end]
        targets = {region: amount for (month, region), amount in snapshot.targets.items() if month == period.month}
        regions = sorted({event.region for event in events} | set(targets))
        return events, targets, regions

    @staticmethod
    def _progress(net: int, target: int | None, period: Period) -> dict:
        target_status = "missing" if target is None else "configured" if target > 0 else "invalid"
        if target_status != "configured":
            return {
                "target_amount": None, "completion_rate": None, "progress_gap_pp": None,
                "target_status": target_status, "progress_status": "no_target",
            }
        rate = Fraction(net * 100, target)
        gap = rate - period.time_progress
        if rate >= 100:
            status = "achieved"
        elif period.remaining_days == 0:
            status = "not_achieved"
        elif gap <= -5:
            status = "needs_attention"
        elif gap < 0:
            status = "slightly_behind"
        else:
            status = "on_track"
        return {
            "target_amount": money(target), "completion_rate": float(rate), "progress_gap_pp": float(gap),
            "target_status": target_status, "progress_status": status,
        }

    @staticmethod
    def _aggregate(events: list[CashflowEvent]) -> Totals:
        totals = Totals()
        for event in events:
            totals.add(event)
        return totals

    @staticmethod
    def _daily(events: list[CashflowEvent], period: Period) -> list[dict]:
        buckets: dict[date, Totals] = defaultdict(Totals)
        for event in events:
            buckets[event.occurred_at.date()].add(event)
        return [
            {"date": day.isoformat(), **buckets[day].payload()}
            for index in range(period.elapsed)
            for day in [period.start.date() + timedelta(days=index)]
        ]

    def overview(self, month: str) -> dict:
        now, snapshot, period = self._snapshot(month)
        events, targets, regions = self._selected(snapshot, period)
        grouped: dict[str, Totals] = defaultdict(Totals)
        for event in events:
            grouped[event.region].add(event)
        rows = [
            {"region": region, **grouped[region].payload(), **self._progress(grouped[region].net, targets.get(region), period)}
            for region in regions
        ]
        # Sort on exact ratios, not rounded/float display percentages.
        rows.sort(key=lambda row: (
            row["completion_rate"] is None,
            Fraction(grouped[row["region"]].net, targets[row["region"]]) if row["completion_rate"] is not None else Fraction(0),
            row["region"],
        ))
        targeted = [region for region in regions if targets.get(region, 0) > 0]
        covered_net = sum(grouped[region].net for region in targeted)
        total_target = sum(targets[region] for region in targeted)
        metrics = {
            **self._aggregate(events).payload(),
            "target_amount": money(total_target) if targeted else None,
            "completion_rate": float(Fraction(covered_net * 100, total_target)) if targeted else None,
        }
        coverage = {
            "targeted_regions": targeted,
            "missing_target_regions": [region for region in regions if region not in targets],
            "invalid_target_regions": [region for region in regions if region in targets and targets[region] <= 0],
            "targeted_net_amount": money(covered_net) if targeted else None,
            "target_amount": metrics["target_amount"], "total_region_count": len(regions),
        }
        attention_status = "not_achieved" if period.remaining_days == 0 else "needs_attention"
        return {
            "meta": period.meta(now, snapshot.data_version), "metrics": metrics, "coverage": coverage,
            "time_progress": float(period.time_progress), "daily": self._daily(events, period),
            "regions": rows, "attention_regions": [row for row in rows if row["progress_status"] == attention_status],
        }

    def region(self, region: str, month: str) -> dict:
        now, snapshot, period = self._snapshot(month)
        events, targets, regions = self._selected(snapshot, period)
        if region not in regions:
            raise DashboardRegionError("地区不存在")
        selected = [event for event in events if event.region == region]
        totals = self._aggregate(selected)
        target = targets.get(region)
        status = self._progress(totals.net, target, period)
        valid = target is not None and target > 0
        remaining = max(target - totals.net, 0) if valid else None
        expected = Fraction(target * period.elapsed, period.days) if valid else None
        progress = {
            "time_progress": float(period.time_progress), "progress_gap_pp": status["progress_gap_pp"],
            "monthly_remaining_amount": money(remaining) if valid else None,
            "over_target_amount": money(max(totals.net - target, 0)) if valid else None,
            "expected_amount": money(expected) if valid else None,
            "schedule_shortfall_amount": money(max(expected - totals.net, 0)) if valid else None,
            "remaining_days": period.remaining_days,
            "required_daily_amount": money(Fraction(remaining, period.remaining_days)) if valid and period.remaining_days else None,
            "target_status": status["target_status"], "progress_status": status["progress_status"],
        }
        grouped: dict[str, Totals] = defaultdict(Totals)
        for event in selected:
            grouped[event.customer_level].add(event)
        context = {
            "version": 1, "source": "dashboard", "region": region,
            "period_start": period.start.isoformat(), "period_end_exclusive": period.end.isoformat(),
            "timezone": TIMEZONE_NAME, "metric": "net_cash_receipts", "metric_version": 1,
        }
        return {
            "meta": period.meta(now, snapshot.data_version), "region": region,
            "metrics": {**totals.payload(), "target_amount": status["target_amount"], "completion_rate": status["completion_rate"]},
            "progress": progress, "daily": self._daily(selected, period),
            "customer_levels": [{"customer_level": level, **grouped[level].payload()} for level in sorted(grouped)],
            "analysis_context": context,
        }
