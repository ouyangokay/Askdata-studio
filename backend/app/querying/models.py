from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SqlExecution:
    sql: str
    success: bool
    columns: list[str] = field(default_factory=list)
    rows: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    diagnostic: dict[str, Any] | None = None
    column_metadata: list[dict[str, Any]] = field(default_factory=list)
    truncated: bool = False




def display_analysis_table(columns, rows):
    """Convert only metadata-declared minor amounts, preserving names and nulls."""
    from decimal import Decimal, ROUND_HALF_UP
    rendered = [c.model_copy(update={'unit': 'yuan'}) if c.unit == 'minor' else c.model_copy() for c in columns]
    output = []
    for row in rows:
        result = dict(row)
        for column in columns:
            value = row.get(column.name)
            if column.unit == 'minor' and value is not None:
                result[column.name] = format((Decimal(str(value)) / Decimal(100)).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), '.2f')
        output.append(result)
    return rendered, output
