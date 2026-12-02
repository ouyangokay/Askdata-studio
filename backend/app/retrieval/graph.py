from __future__ import annotations

import hashlib
import json
from collections import deque
from typing import Any

from ..database import RELATIONS, SCHEMA
from ..security import AccessScope


class SchemaGraphBuilder:
    """根据字段检索结果构建最小连通 Schema 图。"""

    def __init__(self) -> None:
        self.tables = {table["id"]: table for table in SCHEMA}

    def build(
        self,
        hits: list[dict[str, Any]],
        access_scope: AccessScope | dict[str, Any] | None = None,
        relation_catalog: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        scope = (
            access_scope
            if isinstance(access_scope, AccessScope)
            else AccessScope.from_dict(access_scope)
            if access_scope is not None
            else None
        )
        tables_by_id = dict(self.tables)
        request_tables = set(relation_catalog or {})
        if request_tables:
            from ..errors import PipelineStageError
            if not scope or 'admin' not in scope.roles or not scope.allows_table('askdata_mock','cashflow_events'):
                raise PipelineStageError('schema_access_control','无权构建回款关系图')
            for name in request_tables:
                tables_by_id[name] = dict(id=name,label='受控回款流水',database='askdata_mock',
                    description='服务端限定地区/日期的成功支付与退款，事件一行；客户/订单/商品键已唯一关联。',fields=[])
        if scope:
            hits = [
                hit
                for hit in hits
                if (hit["table_id"] in request_tables if request_tables else scope.allows_table(str(hit.get("database_id") or ""), hit["table_id"]))
            ]
        allowed_tables = request_tables or (set(scope.allowed_tables) if scope else set(self.tables))
        selected_tables = set(hit["table_id"] for hit in hits)
        relations = self._shortest_path_relations(selected_tables, allowed_tables)
        graph_tables = set(selected_tables)
        for relation in relations:
            graph_tables.update((relation["left_table"], relation["right_table"]))

        fields: dict[str, dict[str, Any]] = {}
        for hit in hits:
            fields[hit["doc_id"]] = {
                "id": hit["doc_id"],
                "table_id": hit["table_id"],
                "name": hit["field_name"],
                "label": hit["field_label"],
                "type": hit["field_type"],
                "description": hit.get("field_description", ""),
                "role": hit.get("field_role", ""),
                "unit": hit.get("field_unit"),
                "source": hit.get("source", "retrieval"),
                "score": hit.get("score", 0),
            }

        # 补充最短连接路径所需的关联字段。
        for relation in relations:
            for side in ("left", "right"):
                table_id = relation[f"{side}_table"]
                field_name = relation[f"{side}_field"]
                doc_id = f"{table_id}.{field_name}"
                if doc_id in fields:
                    continue
                definition = self._field_definition(table_id, field_name)
                fields[doc_id] = {
                    "id": doc_id,
                    "table_id": table_id,
                    "name": field_name,
                    "label": definition.get("label", field_name),
                    "type": definition.get("type", "未知"),
                    "description": definition.get("description", "关联键"),
                    "role": definition.get("role", "join_key"),
                    "source": "relation_key",
                    "score": 1.0,
                }

        tables = [
            {
                "id": table_id,
                "label": tables_by_id[table_id]["label"],
                "description": tables_by_id[table_id]["description"],
                "domain": tables_by_id[table_id].get("domain", ""),
                "database": tables_by_id[table_id].get("database", "askdata_mock"),
            }
            for table_id in sorted(graph_tables)
            if table_id in tables_by_id
        ]
        joins = [
            {
                **relation,
                "relation_type": relation.get("relation_type", "foreign_key"),
            }
            for relation in relations
        ]
        version_source = json.dumps(
            {"tables": tables, "fields": list(fields.values()), "joins": joins},
            ensure_ascii=False,
            sort_keys=True,
        )
        databases = sorted({table["database"] for table in tables})
        return {
            "relation_catalog": relation_catalog or {},
            "database": databases[0] if len(databases) == 1 else None,
            "databases": databases,
            "graph_version": hashlib.sha256(version_source.encode("utf-8")).hexdigest()[:12],
            "tables": tables,
            "fields": list(fields.values()),
            "joins": joins,
        }

    @staticmethod
    def context_text(graph: dict[str, Any]) -> str:
        lines = [f"数据库: {graph.get('database') or graph.get('databases') or '未确定'} (DuckDB/CSV)"]
        for table in graph.get("tables", []):
            lines.append(f"表 {table['id']}（{table['label']}）：{table['description']}")
            for field in graph.get("fields", []):
                if field["table_id"] == table["id"]:
                    lines.append(
                        f"  - {field['id']} | {field['label']} | {field['type']} | {field.get('description', '')}"
                    )
        if graph.get("relation_catalog"):
            lines.append("检索结果不构成授权；只允许查询本轮受控关系，禁止绕过读取原始支付/退款/订单/客户/商品表。主体和比较期必须区分，不得默认合计。")
            for name, metadata in graph['relation_catalog'].items():
                lines.append(f"受控关系 {name} | scope_id={metadata['scope_id']} | role={metadata['role']} | scope={json.dumps(metadata['scope'],ensure_ascii=False)}")
        for join in graph.get("joins", []):
            lines.append(
                f"关联: {join['left_table']}.{join['left_field']} = "
                f"{join['right_table']}.{join['right_field']} | {join.get('description', '')}"
            )
        return "\n".join(lines)

    def _shortest_path_relations(
        self,
        selected_tables: set[str],
        allowed_tables: set[str],
    ) -> list[dict[str, Any]]:
        if len(selected_tables) < 2:
            return []
        ordered = sorted(selected_tables)
        chosen: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        anchor = ordered[0]
        for target in ordered[1:]:
            for relation in self._bfs(anchor, target, allowed_tables):
                key = (
                    relation["left_table"], relation["left_field"],
                    relation["right_table"], relation["right_field"],
                )
                chosen[key] = relation
        return list(chosen.values())

    @staticmethod
    def _bfs(
        start: str,
        target: str,
        allowed_tables: set[str],
    ) -> list[dict[str, Any]]:
        queue: deque[tuple[str, list[dict[str, Any]]]] = deque([(start, [])])
        visited = {start}
        while queue:
            table, path = queue.popleft()
            if table == target:
                return path
            for relation in RELATIONS:
                if relation["left_table"] == table:
                    neighbor = relation["right_table"]
                elif relation["right_table"] == table:
                    neighbor = relation["left_table"]
                else:
                    continue
                if neighbor not in allowed_tables:
                    continue
                if neighbor not in visited:
                    visited.add(neighbor)
                    queue.append((neighbor, [*path, relation]))
        return []

    def _field_definition(self, table_id: str, field_name: str) -> dict[str, Any]:
        table = self.tables.get(table_id, {})
        return next((field for field in table.get("fields", []) if field["name"] == field_name), {})
