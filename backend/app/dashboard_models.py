"""Pydantic response contracts for the three dashboard APIs."""
from __future__ import annotations

from datetime import date
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, Field


def _calendar_month(value: str) -> str:
    date.fromisoformat(value + "-01")
    return value


MonthValue = Annotated[
    str, Field(pattern=r"^[0-9]{4}-(0[1-9]|1[0-2])$"), AfterValidator(_calendar_month)
]
TargetStatus = Literal["configured", "missing", "invalid"]
ProgressStatus = Literal["needs_attention", "slightly_behind", "on_track", "achieved", "not_achieved", "no_target"]


class DashboardMeta(BaseModel):
    month: MonthValue
    period_start: str
    period_end_exclusive: str
    data_through: str | None
    generated_at: str
    timezone: str
    is_demo: bool
    data_version: str


class Amounts(BaseModel):
    net_amount: str
    payment_amount: str
    refund_amount: str


class Metrics(Amounts):
    target_amount: str | None
    completion_rate: float | None


class DailyPoint(Amounts):
    date: str


class RegionProgress(Metrics):
    region: str
    progress_gap_pp: float | None
    target_status: TargetStatus
    progress_status: ProgressStatus


class Coverage(BaseModel):
    targeted_regions: list[str]
    missing_target_regions: list[str]
    invalid_target_regions: list[str]
    targeted_net_amount: str | None
    target_amount: str | None
    total_region_count: int


class DashboardOptions(BaseModel):
    business_date: str
    timezone: str
    default_month: MonthValue
    available_months: list[MonthValue]
    is_demo: bool
    data_version: str
    data_status: Literal["ready"]


class DashboardOverview(BaseModel):
    meta: DashboardMeta
    metrics: Metrics
    coverage: Coverage
    time_progress: float
    daily: list[DailyPoint]
    regions: list[RegionProgress]
    attention_regions: list[RegionProgress]


class DetailProgress(BaseModel):
    time_progress: float
    progress_gap_pp: float | None
    monthly_remaining_amount: str | None
    over_target_amount: str | None
    expected_amount: str | None
    schedule_shortfall_amount: str | None
    remaining_days: int
    required_daily_amount: str | None
    target_status: TargetStatus
    progress_status: ProgressStatus


class CustomerLevel(Amounts):
    customer_level: str


class DashboardAnalysisContext(BaseModel):
    version: Literal[1]
    source: Literal["dashboard"]
    region: str
    period_start: str
    period_end_exclusive: str
    timezone: str
    metric: Literal["net_cash_receipts"]
    metric_version: Literal[1]


class DashboardRegionDetail(BaseModel):
    meta: DashboardMeta
    region: str
    metrics: Metrics
    progress: DetailProgress
    daily: list[DailyPoint]
    customer_levels: list[CustomerLevel]
    analysis_context: DashboardAnalysisContext
