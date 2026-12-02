from __future__ import annotations

import re
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Iterator

import duckdb
import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.scope import traverse_scope

from ..config import BASE_DIR
from ..database import SCHEMA
from ..security import AccessScope
from .models import SqlExecution


DATABASE_ROOT = BASE_DIR / "data" / "databases"


class DuckDbEngine:
    """将 CSV 目录映射为只读 DuckDB 数据库。

    CSV 文件名作为 SQL 表名使用。
    """

    def __init__(self, database_root: Path | None = None, *, require_managed_finance: bool = True) -> None:
        self.database_root = database_root or DATABASE_ROOT
        self.require_managed_finance = require_managed_finance

    def execute(
        self,
        database: str,
        sql: str,
        access_scope: AccessScope | None = None,
    ) -> SqlExecution:
        try:
            safe_sql = self._validate_sql(database, sql, access_scope)
            with self.connect(database) as connection:
                cursor = connection.execute(safe_sql)
                columns = [item[0] for item in cursor.description or []]
                # DuckDB's Python timezone conversion otherwise requires optional pytz.
                timezone_columns = {item[0] for item in cursor.description or [] if str(item[1]) == "TIMESTAMP WITH TIME ZONE"}
                if timezone_columns:
                    projections = []
                    for name in columns:
                        quoted = '"' + name.replace('"', '""') + '"'
                        projections.append(f"CAST({quoted} AS VARCHAR) AS {quoted}" if name in timezone_columns else quoted)
                    cursor = connection.execute(f"SELECT {', '.join(projections)} FROM ({safe_sql}) AS serialized_result")
                raw_rows = cursor.fetchmany(201)
                rows = [
                    {column: datetime.fromisoformat(value).isoformat() if column in timezone_columns and value is not None else self._json_value(value) for column, value in zip(columns, row)}
                    for row in raw_rows[:200]
                ]
            return SqlExecution(safe_sql, True, columns, rows)
        except (ValueError, ParseError, duckdb.Error, OSError) as exc:
            return SqlExecution(sql, False, error=str(exc))

    @contextmanager
    def connect(self, database: str) -> Iterator[duckdb.DuckDBPyConnection]:
        """创建内存连接并将 CSV 文件注册为只读视图。"""
        folder = self._database_folder(database)
        connection = duckdb.connect(":memory:")
        try:
            csv_files = sorted(folder.glob("*.csv"))
            if not csv_files:
                raise ValueError(f"数据库文件夹没有CSV表：{folder}")
            for csv_path in csv_files:
                table = csv_path.stem
                if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", table):
                    raise ValueError(f"CSV文件名不能作为安全表名：{csv_path.name}")
                path = csv_path.resolve().as_posix().replace("'", "''")
                connection.execute(
                    f'CREATE VIEW "{table}" AS '
                    f"SELECT * FROM read_csv_auto('{path}', header=true, sample_size=-1)"
                )
            if {"payment_events", "refund_events"} <= {path.stem for path in csv_files}:
                connection.execute("""
                    CREATE VIEW cashflow_events AS
                    SELECT 'payment:' || payment_id::VARCHAR AS event_id,
                           'payment' AS event_type, paid_at::TIMESTAMPTZ AS occurred_at,
                           region_snapshot::VARCHAR AS region,
                           customer_level_snapshot::VARCHAR AS customer_level,
                           amount_minor::BIGINT AS signed_amount_minor,
                           amount_minor::BIGINT AS payment_minor, 0::BIGINT AS refund_minor
                    FROM payment_events WHERE status = 'success'
                    UNION ALL
                    SELECT 'refund:' || r.refund_id::VARCHAR, 'refund', r.refunded_at::TIMESTAMPTZ,
                           p.region_snapshot::VARCHAR, p.customer_level_snapshot::VARCHAR,
                           -r.amount_minor::BIGINT, 0::BIGINT, r.amount_minor::BIGINT
                    FROM refund_events r JOIN payment_events p USING (payment_id)
                    WHERE r.status = 'success' AND p.status = 'success'
                """)
            yield connection
        finally:
            connection.close()

    def execute_analysis(self, database, sql, access_scope, execution_context, execution_control=None):
        from .analysis_scope import analysis_relation_catalog
        from .analysis_sql_guard import validate_analysis_sql, AnalysisSqlRejected
        from ..models import AnalysisExecutionContext
        try:
            context = AnalysisExecutionContext.model_validate(execution_context)
            required = {"payment_events", "refund_events", "orders_current", "orders_history", "customers", "products"}
            if (database != "askdata_mock" or access_scope is None or
                "admin" not in access_scope.roles or context.user_id != access_scope.user_id or
                not all(access_scope.allows_table(database, table) for table in required)):
                raise AnalysisSqlRejected("permission_denied", "Analysis identity or source permissions denied", sql)
            if execution_control is not None: execution_control.check()
            catalog = analysis_relation_catalog(context)
            verified = validate_analysis_sql(sql, context, catalog)
            with self.connect_analysis(database, context, execution_control) as (connection, _):
                if execution_control is not None: execution_control.check()
                cursor = connection.execute(verified["sql"])
                columns = [column[0] for column in cursor.description]
                # Normalize timestamps without depending on optional pytz.
                if any(str(column[1]) == "TIMESTAMP WITH TIME ZONE" for column in cursor.description):
                    projection = [f'CAST("{name.replace(chr(34),chr(34)*2)}" AS VARCHAR) AS "{name.replace(chr(34),chr(34)*2)}"' if str(column[1]) == "TIMESTAMP WITH TIME ZONE" else '"'+name.replace('"','""')+'"' for name,column in zip(columns,cursor.description)]
                    cursor = connection.execute("SELECT "+", ".join(projection)+" FROM ("+verified["sql"]+") AS serialized")
                rows = cursor.fetchmany(context.budget.max_rows + 1)
                return SqlExecution(verified["sql"], True, columns,
                    [{name:self._json_value(value) for name,value in zip(columns,row)} for row in rows[:context.budget.max_rows]],
                    column_metadata=verified["columns"], truncated=len(rows)>context.budget.max_rows)
        except AnalysisSqlRejected as exc:
            return SqlExecution(sql, False, error=str(exc), diagnostic=exc.diagnostic)
        except (ValueError, RuntimeError, duckdb.Error, OSError) as exc:
            return SqlExecution(sql, False, error=str(exc), diagnostic=dict(stage="analysis_execution",code="execution_error",message=str(exc),rejected_sql=sql))

    @contextmanager
    def connect_analysis(self, database: str, execution_context, execution_control=None):
        """Fresh server-owned connection plus scoped catalog; no global mutation.

        This is not exposed through execute/MCP until the SQL guard is installed.
        """
        from .analysis_scope import build_analysis_scope
        if database != "askdata_mock":
            raise ValueError("Analysis scopes only support askdata_mock")
        with self.connect(database) as connection:
            if execution_control is not None: execution_control.attach(connection)
            try:
                catalog = build_analysis_scope(connection, execution_context)
                if execution_control is not None: execution_control.check()
                yield connection, catalog
            finally:
                if execution_control is not None: execution_control.detach()

    def _validate_sql(
        self,
        database: str,
        sql: str,
        access_scope: AccessScope | None = None,
    ) -> str:
        cleaned = self.clean_sql(sql).rstrip(";").strip()
        statements = [item for item in sqlglot.parse(cleaned, read="duckdb") if item]
        if len(statements) != 1:
            raise ValueError("一次只允许执行一条SQL")
        statement = statements[0]
        if not isinstance(statement, exp.Query):
            raise ValueError("只允许执行SELECT/WITH只读查询")
        forbidden_nodes = {
            "insert", "update", "delete", "merge", "create", "drop", "alter",
            "copy", "attach", "detach", "command", "transaction", "grant", "revoke",
        }
        if any(node.key in forbidden_nodes for node in statement.walk()):
            raise ValueError("SQL包含禁止的写入或管理操作")

        # 查询必须显式列出返回字段。
        for select in statement.find_all(exp.Select):
            if any(
                isinstance(projection, exp.Star)
                or isinstance(projection, exp.Column) and projection.is_star
                for projection in select.expressions
            ):
                raise ValueError("不允许使用SELECT *，必须明确列出查询字段")

        if access_scope and not access_scope.allows_database(database):
            raise ValueError("当前用户无权访问该数据库")

        allowed = {
            table["id"] for table in SCHEMA if table.get("database", "askdata_mock") == database
        }
        referenced = {
            source.name
            for scope in traverse_scope(statement)
            for source in scope.sources.values()
            if isinstance(source, exp.Table)
        }
        unknown = {name for name in referenced if name not in allowed}
        if unknown:
            raise ValueError(f"SQL引用了未知数据表：{', '.join(sorted(unknown))}")
        if access_scope:
            denied = {
                table
                for table in referenced
                if not access_scope.allows_table(database, table)
            }
            if denied:
                raise ValueError("SQL引用了当前用户无权访问的数据表")
        if self.require_managed_finance and referenced.intersection({"cashflow_events", "payment_events", "refund_events"}):
            from ..demo_data_lifecycle import require_ready_dataset
            require_ready_dataset(self._database_folder(database))
        return cleaned

    def _database_folder(self, database: str) -> Path:
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", database):
            raise ValueError("数据库名称不合法")
        folder = (self.database_root / database).resolve()
        root = self.database_root.resolve()
        if root not in folder.parents or not folder.is_dir():
            raise ValueError(f"本地CSV数据库不存在：{database}")
        return folder

    @staticmethod
    def clean_sql(text: str) -> str:
        cleaned = text.strip()
        cleaned = re.sub(r"^```(?:sql)?\s*|\s*```$", "", cleaned, flags=re.I)
        return cleaned.strip()

    @staticmethod
    def _json_value(value: Any) -> Any:
        if isinstance(value, (date, datetime)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        return value
