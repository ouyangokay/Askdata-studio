from __future__ import annotations

from typing import Any, Literal
from datetime import datetime, timedelta, timezone
from pydantic import model_validator

from pydantic import BaseModel, Field, ConfigDict


class ConfirmedField(BaseModel):
    name: str
    aggregation: Literal["auto", "group", "sum", "avg", "count", "max", "min"] = "auto"
    tableId: str | None = None


class AnalysisTableInput(BaseModel):
    task_id: str
    title: str
    query: str = ""
    columns: list[str] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)


class AnalysisContext(BaseModel):
    version: Literal[1]
    source: Literal["dashboard"]
    region: str = Field(min_length=1, max_length=80)
    period_start: datetime
    period_end_exclusive: datetime
    timezone: Literal["Asia/Shanghai"]
    metric: Literal["net_cash_receipts"]
    metric_version: Literal[1]

    @model_validator(mode="after")
    def validate_days(self):
        for value in (self.period_start, self.period_end_exclusive):
            if value.utcoffset() != timedelta(hours=8) or any((value.hour, value.minute, value.second, value.microsecond)):
                raise ValueError("Expected Shanghai midnight boundaries")
        today = datetime.now(timezone(timedelta(hours=8))).replace(hour=0, minute=0, second=0, microsecond=0)
        if self.period_end_exclusive > today:
            raise ValueError("Analysis interval must contain only completed Shanghai days")
        if self.period_start >= self.period_end_exclusive:
            raise ValueError("Invalid analysis interval")
        return self


class WorkspaceConfig(BaseModel):
    analysis_context: AnalysisContext | None = None
    schema_fields: list[ConfirmedField] = Field(default_factory=list)
    analysis_table_ids: list[str] = Field(default_factory=list)
    analysis_tables: list[AnalysisTableInput] = Field(default_factory=list)
    # 兼容旧版前端的 fields 属性。
    fields: list[ConfirmedField] = Field(default_factory=list)


class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    session_id: str = "demo-session"
    workspace: WorkspaceConfig | None = None


class ClarificationRequest(BaseModel):
    option_id: str


class ClarificationOption(BaseModel):
    id: str
    label: str
    description: str
    recommended: bool = False


class Clarification(BaseModel):
    parameter: str = "other"
    question: str
    reason: str
    options: list[ClarificationOption]


class Interpretation(BaseModel):
    metric: str
    dimension: str
    time_range: str
    table: str
    assumptions: list[str] = []


class AnalysisScope(BaseModel):
    scope_id: str = Field(min_length=1)
    role: Literal["subject", "comparison"]
    region: str = Field(min_length=1, max_length=80)
    period_start: datetime
    period_end_exclusive: datetime
    purpose: str = Field(min_length=1)

    @model_validator(mode="after")
    def validate_interval(self):
        AnalysisContext(version=1, source="dashboard", region=self.region,
                        period_start=self.period_start, period_end_exclusive=self.period_end_exclusive,
                        timezone="Asia/Shanghai", metric="net_cash_receipts", metric_version=1)
        return self


class QueryItem(BaseModel):
    item_id: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)
    scope_ids: list[str] = Field(min_length=1)
    metrics: list[str] = Field(min_length=1)
    output_unit: Literal["minor", "yuan", "ratio", "count", "text"] = "minor"
    required: bool = True


class AnalysisPlan(BaseModel):
    plan_id: str = Field(min_length=1)
    version: int = Field(ge=1)
    items: list[QueryItem] = Field(min_length=1, max_length=8)
    requested_scopes: list[AnalysisScope] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_dependencies(self):
        by_id = {item.item_id: item for item in self.items}
        if len(by_id) != len(self.items):
            raise ValueError("Duplicate item_id")
        visiting, visited = set(), set()
        def visit(key):
            if key not in by_id or key in visiting:
                raise ValueError("Unknown or cyclic dependency")
            if key in visited:
                return
            visiting.add(key)
            for dependency in by_id[key].depends_on:
                visit(dependency)
            visiting.remove(key)
            visited.add(key)
        for key in by_id:
            visit(key)
        return self


class AnalysisBudget(BaseModel):
    # Hard ceilings; later executors may lower these, never silently raise them.
    database_calls: int = Field(default=8, ge=1, le=8)
    model_calls: int = Field(default=12, ge=1, le=12)
    item_timeout_seconds: int = Field(default=60, ge=1, le=60)
    active_timeout_seconds: int = Field(default=240, ge=1, le=240)
    confirmation_ttl_seconds: int = Field(default=900, ge=1, le=900)
    max_rows: int = Field(default=200, ge=1, le=200)


AnalysisExecutionStatus = Literal["planned", "waiting_confirmation", "approved", "running", "completed", "partial", "failed", "cancelled", "expired"]
ANALYSIS_TRANSITIONS = {
    "planned": frozenset({"running", "waiting_confirmation", "cancelled", "failed"}),
    "waiting_confirmation": frozenset({"approved", "cancelled", "expired"}),
    "approved": frozenset({"running", "cancelled", "expired"}),
    "running": frozenset({"waiting_confirmation", "completed", "partial", "failed", "cancelled"}),
    **{state: frozenset() for state in ("completed", "partial", "failed", "cancelled", "expired")},
}


class AnalysisExecutionContext(BaseModel):
    """Server-owned value; never accepted as client workspace authorization."""
    user_id: str = Field(min_length=1)
    session_id: str = Field(min_length=1)
    turn_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    plan_version: int = Field(ge=1)
    default_context_version: int = Field(ge=1)
    default_context: AnalysisContext
    subject_scope: AnalysisScope
    approved_scopes: list[AnalysisScope] = Field(default_factory=list)
    confirmation_ids: list[str] = Field(default_factory=list)
    budget: AnalysisBudget = Field(default_factory=AnalysisBudget)

    @model_validator(mode="after")
    def validate_subject(self):
        subject, default = self.subject_scope, self.default_context
        if subject.role != "subject" or (subject.region, subject.period_start, subject.period_end_exclusive) != (default.region, default.period_start, default.period_end_exclusive):
            raise ValueError("Subject must match the default context")
        scopes = [subject, *self.approved_scopes]
        if len({scope.scope_id for scope in scopes}) != len(scopes):
            raise ValueError("Duplicate scope_id")
        if any(scope.role != "comparison" for scope in self.approved_scopes):
            raise ValueError("Additional scopes must be comparison scopes")
        return self


class AnalysisConfirmation(BaseModel):
    confirmation_id: str
    user_id: str
    session_id: str
    turn_id: str
    plan_id: str
    plan_version: int = Field(ge=1)
    default_context_version: int = Field(ge=1)
    requested_scopes: list[AnalysisScope] = Field(min_length=1)
    status: Literal["waiting_confirmation", "approved", "cancelled", "expired"] = "waiting_confirmation"
    created_at: datetime
    expires_at: datetime

    @model_validator(mode="after")
    def validate_expiry(self):
        if self.created_at.tzinfo is None or self.expires_at.tzinfo is None or not 0 < (self.expires_at-self.created_at).total_seconds() <= 900:
            raise ValueError("Confirmation needs aware times and TTL <= 900 seconds")
        return self


class ConfirmationDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    confirmation_id: str
    plan_version: int = Field(ge=1)
    decision: Literal["confirm", "cancel"]


class AnalysisRetryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan_version: int = Field(ge=1)
    result_version: int = Field(ge=1)


class AnalysisColumn(BaseModel):
    name: str
    metric: str | None = None
    unit: Literal["minor", "yuan", "ratio", "count", "text", "date"]
    source_expression: str


class AnalysisDiagnostic(BaseModel):
    stage: str
    code: str
    message: str
    rejected_sql: str | None = None


class AnalysisItemResult(BaseModel):
    item_id: str
    purpose: str
    status: Literal["succeeded", "failed", "skipped", "cancelled", "unauthorized", "timeout", "budget_exhausted"]
    scope_ids: list[str]
    evidence_id: str | None = None
    queried_at: datetime | None = None
    sql: str | None = None
    columns: list[AnalysisColumn] = Field(default_factory=list)
    rows: list[dict[str, Any]] = Field(default_factory=list)
    truncated: bool = False
    diagnostic: AnalysisDiagnostic | None = None
    attempt: int = Field(default=1, ge=1)
    result_version: int = Field(default=1, ge=1)
    dependency_evidence_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def validate_success(self):
        if self.status == "succeeded":
            if not self.evidence_id or not self.sql or not self.queried_at or self.queried_at.tzinfo is None:
                raise ValueError("Success requires evidence, SQL and aware query time")
        elif self.queried_at is not None or self.rows:
            raise ValueError("Failed items cannot contain successful query time or rows")
        return self


class MissingAnalysisItem(BaseModel):
    item_id: str
    purpose: str
    reason: str
    status: Literal["failed", "skipped", "cancelled", "unauthorized", "timeout", "budget_exhausted", "waiting_confirmation"]


class QueryResult(BaseModel):
    analysis_plan: AnalysisPlan | None = None
    execution_context: AnalysisExecutionContext | None = None
    execution_status: AnalysisExecutionStatus | None = None
    completeness: Literal["complete", "partial", "none", "waiting"] | None = None
    requested_analysis_context: AnalysisContext | None = None
    confirmation: AnalysisConfirmation | None = None
    query_results: list[AnalysisItemResult] = Field(default_factory=list)
    result_history: list[AnalysisItemResult] = Field(default_factory=list)
    missing_items: list[MissingAnalysisItem] = Field(default_factory=list)
    primary_item_id: str | None = None
    evidence_refs: list[str] = Field(default_factory=list)

    queried_at: datetime | None = None
    effective_analysis_context: AnalysisContext | None = None
    task_id: str
    status: Literal["waiting_clarification", "completed", "failed"]
    route: Literal["database_query", "data_qa", "direct_response"]
    message: str
    interpretation: Interpretation | None = None
    clarification: Clarification | None = None
    steps: list[str] = []
    sql: str | None = None
    columns: list[str] = []
    rows: list[dict[str, Any]] = []
    analysis: str | None = None
    saved: bool = False
    route_reason: str | None = None
    retrieval: dict[str, Any] | None = None
    execution_log: list[dict[str, Any]] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    result_title: str | None = None
    analysis_sources: list[dict[str, Any]] = Field(default_factory=list)
    standalone_query: str | None = None
    schema_graph: dict[str, Any] | None = None
    workflow_mode: str | None = None


class SchemaField(BaseModel):
    name: str
    label: str
    type: str
    description: str = ""
    aliases: list[str] = Field(default_factory=list)
    role: str = ""
    aggregation: str = "none"


class SchemaTable(BaseModel):
    id: str
    label: str
    description: str
    fields: list[SchemaField]
    database: str = "askdata_mock"
    domain: str = ""
    business_terms: list[str] = Field(default_factory=list)
    primary_key: list[str] = Field(default_factory=list)


class SaveMemoryRequest(BaseModel):
    task_id: str


class SaveFieldMemoryRequest(BaseModel):
    table_id: str
    name: str
    label: str
    field_type: str


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
