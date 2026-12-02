from __future__ import annotations

from typing import Any

from ..database import SCHEMA
from ..models import Clarification, Interpretation, QueryResult
from ..querying.models import SqlExecution


class ResultBuilder:
    """将工作流状态转换为 API 响应。"""

    @staticmethod
    def qa(
        task_id: str,
        answer: str,
        intent: dict[str, Any],
        analysis_sources: list[dict[str, Any]],
    ) -> QueryResult:
        return QueryResult(
            task_id=task_id,
            status="completed",
            route="data_qa",
            message="已进入数据问答，没有重复查询数据库。",
            columns=[],
            rows=[],
            analysis=answer,
            route_reason=str(intent.get("reason") or "数据问答"),
            steps=["一级意图路由：数据问答", "读取可用分析上下文", "生成文字回答"],
            result_title="结果解读",
            analysis_sources=analysis_sources,
            workflow_mode="qa",
        )

    @staticmethod
    def direct_response(
        task_id: str,
        response: str,
        intent: dict[str, Any],
        execution_log: list[dict[str, Any]],
    ) -> QueryResult:
        response_type = str(intent.get("response_type") or "answer")
        fallback_used = intent.get("source") == "model_unavailable_fallback"
        return QueryResult(
            task_id=task_id,
            status="completed",
            route="direct_response",
            message="请补充说明" if response_type == "clarification" else "已直接回答",
            columns=[],
            rows=[],
            analysis=response,
            route_reason=str(intent.get("reason") or "预处理模型直接回复"),
            steps=["一次请求预处理", "预处理模型直接生成回复"],
            execution_log=execution_log,
            workflow_mode="route_fallback" if fallback_used else "direct_response",
        )

    @staticmethod
    def waiting(state: dict[str, Any]) -> QueryResult:
        payload = state.get("clarification") or {}
        clarification = Clarification(
            parameter=str(payload.get("parameter") or "other"),
            question=str(payload.get("question") or "请补充本次查询所需信息"),
            reason=str(payload.get("reason") or "该信息会改变查询结果"),
            options=payload.get("options") or [],
        )
        labels = "、".join(item.label for item in clarification.options)
        return QueryResult(
            task_id=state["task_id"],
            status="waiting_clarification",
            route="database_query",
            message="查询已暂停，等待你的补充信息。",
            clarification=clarification,
            analysis=f"{clarification.question} 你可以直接回复：{labels}。",
            route_reason=str(state.get("intent", {}).get("reason") or "问数"),
            retrieval=ResultBuilder.public_retrieval(state.get("retrieval") or {}),
            standalone_query=state.get("standalone_query"),
            schema_graph=state.get("schema_graph"),
            steps=["一次请求预处理：路由并提取检索词", "召回字段并构建Schema图", "LangGraph暂停并等待用户回复"],
            workflow_mode=str(state.get("workflow_mode") or "langgraph_hitl"),
        )

    @staticmethod
    def completed(
        state: dict[str, Any],
        executions: list[SqlExecution],
        combined: SqlExecution,
        final: dict[str, Any],
        tool_calls: list[dict[str, Any]],
        execution_log: list[dict[str, Any]],
    ) -> QueryResult:
        graph = state.get("schema_graph") or {}
        table_ids = [item["id"] for item in graph.get("tables", [])]
        table_labels = [item["label"] for item in SCHEMA if item["id"] in table_ids]
        metric_columns = [
            column for column in combined.columns
            if any(term in column for term in ("额", "数", "率", "平均", "目标"))
        ]
        dimension_columns = [column for column in combined.columns if column not in metric_columns]
        mode = str(state.get("workflow_mode") or "single_database_agent")
        steps = [
            "一次预处理：上下文聚合、问答/问数路由、检索词提取",
            *([f"独立查询改写：{state.get('standalone_query')}"] if state.get("rewritten") else []),
            "BM25与Dense召回，经RRF融合和Rerank阈值筛选",
            f"构建Schema图：{len(graph.get('tables', []))}张表 / {len(graph.get('fields', []))}个字段",
            "单库智能体选择MCP工具并生成SQL" if mode == "single_database_agent" else "多库路径：按数据库生成Handoff",
            "通过MCP数据库工具调用DuckDB并整理结果",
        ]
        context = (state.get("workspace") or {}).get("analysis_context")
        time_range = "、".join((state.get("extraction") or {}).get("time_expressions") or []) or "未指定"
        assumptions = ["Schema字段经过Rerank阈值筛选", "用户拖入字段为确定性约束"]
        if context:
            time_range = f"{context['period_start']} 至 {context['period_end_exclusive']}（结束时间不包含，Asia/Shanghai）"
            assumptions = [f"地区：{context['region']}", "净回款 = 成功支付 - 成功退款，按各自发生时间统计", "沿用明确完整日区间，不随查询日期滚动"]
            steps = ["校验管理员身份、地区、完整日区间和指标版本", "选择共享净回款流水 cashflow_events", "执行前校验地区、时间和净回款口径", "通过MCP数据库工具查询最新流水，整数分计算后转换为元"]
        if state.get("analysis_sources"):
            steps.append(f"综合分析{len(state['analysis_sources'])}张用户指定历史表")
        return QueryResult(
            task_id=state["task_id"],
            status="completed" if final.get("valid", True) else "failed",
            route="database_query",
            message="查询完成" if final.get("valid", True) else "结果校验未通过",
            interpretation=Interpretation(
                metric="、".join(metric_columns) or "查询结果指标",
                dimension="、".join(dimension_columns) or "无分组维度",
                time_range=time_range,
                table="、".join(table_labels) or "Schema召回数据表",
                assumptions=assumptions,
            ),
            steps=steps,
            sql=combined.sql,
            columns=combined.columns,
            rows=combined.rows,
            analysis=final.get("analysis"),
            route_reason=str(state.get("intent", {}).get("reason") or "问数"),
            retrieval=ResultBuilder.public_retrieval(state.get("retrieval") or {}),
            execution_log=execution_log,
            tool_calls=tool_calls,
            result_title=final.get("title") or "查询结果",
            analysis_sources=state.get("analysis_sources") or [],
            standalone_query=state.get("standalone_query"),
            schema_graph=graph,
            workflow_mode=mode,
        )

    @staticmethod
    def analysis_report(state,report):
        """Minimal evidence-preserving envelope; Task-10 adds richer conclusions."""
        from ..models import AnalysisExecutionContext,AnalysisPlan
        from decimal import Decimal
        execution=AnalysisExecutionContext.model_validate(state['execution_context'])
        plan=AnalysisPlan.model_validate(state['analysis_plan'])
        from ..models import MissingAnalysisItem
        from ..querying.models import display_analysis_table
        # Derive missing purposes from the frozen plan, including absent items.
        result_by_id={r.item_id:r for r in report.query_results}
        missing_by_id={m.item_id:m for m in report.missing_items}
        for item in plan.items:
            result=result_by_id.get(item.item_id)
            if result is None:
                missing_by_id[item.item_id]=MissingAnalysisItem(item_id=item.item_id,purpose=item.purpose,status='skipped',reason='计划项未执行')
            elif result.status!='succeeded':
                existing=missing_by_id.get(item.item_id)
                status='waiting_confirmation' if existing and existing.status=='waiting_confirmation' else result.status
                missing_by_id[item.item_id]=MissingAnalysisItem(item_id=item.item_id,purpose=item.purpose,status=status,reason=existing.reason if existing else result.diagnostic.message if result.diagnostic else '计划项未成功')
        missing=list(missing_by_id.values())
        successful=[r for r in report.query_results if r.status=='succeeded']
        primary=next((r for r in successful if r.scope_ids==[execution.subject_scope.scope_id]),None)
        waiting=report.execution_status=='waiting_confirmation' or any(m.status=='waiting_confirmation' for m in missing)
        columns=[];rows=[]
        if primary:
            display_columns,rows=display_analysis_table(primary.columns,primary.rows)
            legacy={'net_cash_receipts_minor':'净回款额','payment_minor':'支付金额','refund_minor':'退款金额','dimension':'分析维度'}
            mapping={c.name:legacy.get(c.name,c.name) for c in display_columns}
            if len(set(mapping.values())) != len(mapping):
                mapping={c.name:c.name for c in display_columns}
            rows=[{mapping[key]:value for key,value in row.items()} for row in rows]
            columns=[mapping[c.name] for c in display_columns]
        message='等待本轮额外范围确认' if waiting else '部分完成' if successful and missing else '查询完成' if successful else '查询未完成'
        labels={'failed':'失败','skipped':'未执行','cancelled':'已取消','unauthorized':'未授权','timeout':'超时','budget_exhausted':'预算耗尽','waiting_confirmation':'等待确认'}
        details='；'.join(f"{m.purpose}（{labels[m.status]}：{m.reason}）" for m in missing)
        explanation=message+'。'
        if details:
            explanation+='未完成：'+details+'。缺失项不能按零处理，不能据此作完整净回款归因。'
        else:
            explanation+='结论仅限已有成功证据；相关贡献属于总额的一部分，不能重复相加。'
        if any(not r.rows for r in successful):explanation+='存在成功但无数据的查询项。'
        if any(r.truncated for r in successful):explanation+='部分结果已截断，不能据此视为完整明细。'
        return QueryResult(task_id=state['task_id'],status='waiting_clarification' if waiting else 'failed' if report.execution_status=='cancelled' else 'completed' if successful else 'failed',
            route='database_query',message=message,analysis=explanation,
            execution_status=report.execution_status,completeness='waiting' if waiting else 'partial' if successful and missing else 'complete' if successful else 'none',
            interpretation=Interpretation(metric='净回款及成功流水',dimension='按计划项分析',time_range=f'{execution.default_context.period_start.isoformat()} 至 {execution.default_context.period_end_exclusive.isoformat()}（结束时间不包含）',table='受控回款关系',assumptions=['金额来源于成功流水及支付快照；比较范围仅用于本轮']),
            analysis_plan=plan,execution_context=execution,requested_analysis_context=execution.default_context,
            query_results=report.query_results,missing_items=missing,
            primary_item_id=primary.item_id if primary else None,queried_at=primary.queried_at if primary else None,
            effective_analysis_context=execution.default_context if primary else None,
            sql=primary.sql if primary else None,columns=columns,rows=rows,
            evidence_refs=[r.evidence_id for r in successful],confirmation=state.get('confirmation'),
            retrieval=ResultBuilder.public_retrieval(state.get('retrieval') or {}),schema_graph=state.get('schema_graph'),workflow_mode='analysis_plan')

    @staticmethod
    def failed(state: dict[str, Any], execution: SqlExecution, log: list[dict[str, Any]]) -> QueryResult:
        return QueryResult(
            task_id=state["task_id"],
            status="failed",
            route="database_query",
            message="SQL生成或执行失败",
            analysis=execution.error,
            sql=execution.sql or None,
            route_reason=str(state.get("intent", {}).get("reason") or "问数"),
            retrieval=ResultBuilder.public_retrieval(state.get("retrieval") or {}),
            execution_log=log,
            standalone_query=state.get("standalone_query"),
            schema_graph=state.get("schema_graph"),
            workflow_mode=str(state.get("workflow_mode") or "single_database_agent"),
        )

    @staticmethod
    def public_retrieval(retrieval: dict[str, Any]) -> dict[str, Any]:
        visible = {
            "query", "retrieval_terms", "extraction", "embedding_source",
            "rerank_source", "threshold", "bm25_count", "dense_count", "rrf_count",
            "candidate_count", "selected_count", "hits", "table_candidates",
            "low_confidence_candidates", "schema_graph",
        }
        return {key: value for key, value in retrieval.items() if key in visible}
