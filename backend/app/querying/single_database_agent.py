from __future__ import annotations

import json
from fnmatch import fnmatch
from typing import Any, Callable

from ..errors import PipelineStageError
from ..mcp_runtime.client import LocalMcpClient
from ..model_client import ModelClient
from ..skills import SkillDefinition


class SingleDatabaseAgent:
    """让模型通过MCP工具完成单数据库查询。"""

    def __init__(
        self,
        model_client: ModelClient,
        mcp_client_factory: Callable[[dict[str, Any]], LocalMcpClient],
        skill: SkillDefinition,
        max_tool_calls: int = 3,
    ) -> None:
        self.model_client = model_client
        self.mcp_client_factory = mcp_client_factory
        self.skill = skill
        self.max_tool_calls = min(max_tool_calls, skill.max_tool_calls)

    def prepare(
        self,
        query: str,
        database: str,
        schema_graph: dict[str, Any],
        schema_context: str,
        retrieval: dict[str, Any],
        workspace: dict[str, Any],
        access_scope: dict[str, Any],
    ) -> dict[str, Any]:
        database_tool = f"query_{database}"
        mcp_client = self.mcp_client_factory(access_scope)

        # 每次请求都通过MCP tools/list获取当前工具定义。
        catalog = mcp_client.list_tools()
        tools = [
            tool
            for tool in catalog
            if any(fnmatch(tool["name"], pattern) for pattern in self.skill.allowed_tools)
            and (not tool["name"].startswith("query_") or tool["name"] == database_tool)
        ]
        tool_names = {tool["name"] for tool in tools}
        if database_tool not in tool_names:
            raise PipelineStageError(
                "mcp_tool_discovery",
                f"没有找到数据库工具：{database_tool}",
            )

        system = f"你是单数据库问数智能体。\n\n{self.skill.instructions}"

        observations: list[dict[str, Any]] = []
        tool_trace: list[dict[str, Any]] = []
        context = workspace.get("analysis_context")
        required_sql = None
        allowed_sql = []
        if context:
            from ..models import AnalysisContext
            parsed = AnalysisContext.model_validate(context)
            region = parsed.region.replace("'", "''")
            predicate = (f" FROM cashflow_events WHERE region = '{region}' "
                         f"AND occurred_at >= TIMESTAMPTZ '{parsed.period_start.isoformat()}' "
                         f"AND occurred_at < TIMESTAMPTZ '{parsed.period_end_exclusive.isoformat()}'")
            amounts = ("COALESCE(SUM(signed_amount_minor), 0) AS net_cash_receipts_minor, "
                       "COALESCE(SUM(payment_minor), 0) AS payment_minor, "
                       "COALESCE(SUM(refund_minor), 0) AS refund_minor")
            for dimension in (None, "customer_level", "region", "strftime(timezone('Asia/Shanghai', occurred_at), '%Y-%m-%d')"):
                prefix = f"{dimension} AS dimension, " if dimension else ""
                suffix = " GROUP BY 1 ORDER BY 1" if dimension else ""
                allowed_sql.append("SELECT " + prefix + amounts + predicate + suffix)
            required_sql = allowed_sql[0]
        base_payload = {
            "query": query,
            "effective_analysis_context": context,
            "required_context_sql": required_sql,
            "allowed_context_sql": allowed_sql,
            "database": database,
            "schema_graph": schema_graph,
            "retrieval": {
                "threshold": retrieval.get("threshold"),
                "selected_fields": retrieval.get("hits", []),
                "low_confidence_candidates": retrieval.get("low_confidence_candidates", []),
            },
            "confirmed_fields": workspace.get("schema_fields", []),
            "confirmed_parameters": workspace.get("confirmed_parameters", {}),
            "schema_text": schema_context,
            "mcp_tools": tools,
        }

        try:
            for call_index in range(1, self.max_tool_calls + 1):
                payload = {**base_payload, "tool_results": observations}
                decision = self.model_client.chat_json(
                    system,
                    json.dumps(payload, ensure_ascii=False),
                )

                action = str(decision.get("action") or "")
                if action not in self.skill.output_actions:
                    raise ValueError(f"Skill不允许输出动作：{action}")

                if action == "clarify":
                    clarification = decision.get("clarification")
                    if not isinstance(clarification, dict) or len(
                        clarification.get("options") or []
                    ) < 2:
                        raise ValueError("智能体返回的澄清信息不完整")
                    return {
                        "action": "clarify",
                        "clarification": clarification,
                        "tool_trace": tool_trace,
                    }

                if action != "call_tool":
                    raise ValueError("智能体必须返回call_tool或clarify")

                tool_name = str(decision.get("tool_name") or "")
                arguments = decision.get("arguments")
                if tool_name not in tool_names:
                    raise ValueError(f"智能体选择了未提供的MCP工具：{tool_name}")
                if not isinstance(arguments, dict):
                    raise ValueError("MCP工具参数必须是JSON对象")

                if required_sql and tool_name.startswith("query_"):
                    submitted_sql = str(arguments.get("sql") or "").strip().rstrip(";")
                    if submitted_sql not in allowed_sql:
                        raise ValueError("Analysis context SQL mismatch: use required_context_sql exactly; region, interval and net receipts must match")
                tool_result = mcp_client.call_tool(tool_name, arguments)
                trace = {
                    "call_index": call_index,
                    "tool": tool_name,
                    "arguments": arguments,
                    "result": tool_result,
                    "reason": str(decision.get("reason") or ""),
                }
                tool_trace.append(trace)

                if tool_name == database_tool:
                    return {
                        "action": "executed",
                        "execution": tool_result,
                        "tool_trace": tool_trace,
                        "source": "model_mcp",
                    }

                observations.append({"tool": tool_name, "result": tool_result})

            raise ValueError(f"MCP工具调用超过上限：{self.max_tool_calls}")
        except PipelineStageError:
            raise
        except (RuntimeError, KeyError, TypeError, ValueError) as exc:
            raise PipelineStageError("single_database_agent", str(exc)) from exc


    def _analysis_model(self, deadline):
        # No hidden HTTP retry loop may exceed the shared model-call budget.
        import time
        from dataclasses import replace
        if type(self.model_client) is ModelClient:
            config=replace(self.model_client.config,max_retries=0,timeout=max(.001,min(self.model_client.config.timeout,deadline-time.monotonic())))
            return ModelClient(config)
        return self.model_client

    def plan_analysis(self, query, execution_context, schema_graph, run_budget):
        import time
        from ..models import AnalysisPlan, AnalysisBudget
        from .analysis_executor import AnalysisExecutor, ExecutionControl
        from .analysis_scope import analysis_relation_catalog
        configured=getattr(getattr(self.model_client,"config",None),"analysis_budget",execution_context.budget)
        for field in AnalysisBudget.model_fields:
            setattr(run_budget.limits,field,min(getattr(run_budget.limits,field),getattr(execution_context.budget,field),getattr(configured,field)))
        run_budget.item_seconds=min(run_budget.item_seconds,run_budget.limits.item_timeout_seconds)
        runner=AnalysisExecutor(sql_provider=None,mcp_factory=None,run_budget=run_budget)
        run_budget.start()
        deadline=time.monotonic()+min(run_budget.item_seconds,max(0,run_budget.remaining()))
        control=ExecutionControl(deadline)
        try:
            payload=dict(query=query,plan_id=execution_context.plan_id,version=execution_context.plan_version,
                         schema_graph=schema_graph,relations=analysis_relation_catalog(execution_context))
            decision=runner.call_model(lambda:self._analysis_model(deadline).chat_json(
                self.skill.instructions+"\n当前是规划模式。返回 action=plan, plan={plan_id,version,items:[item_id,purpose,depends_on,scope_ids,metrics,output_unit,required],requested_scopes:[scope_id,role=comparison,region,period_start,period_end_exclusive,purpose]}。每个 items 元素的 metrics 必须是字符串数组，例如 [\"净回款\",\"支付\"]，不能包含对象或SQL表达式。主体scope_id=subject，已由服务端提供，不能放入 requested_scopes；无额外范围时 requested_scopes 必须为空数组。范围外需求必须给出具体requested_scopes，不能把主体改掉。可先列主体项再列对比项。不执行SQL，范围申请不构成授权。",
                json.dumps(payload,ensure_ascii=False)),deadline,control)
            if decision.get('action')!='plan':raise ValueError('Expected an analysis plan')
            from copy import deepcopy
            raw_plan=deepcopy(decision['plan'])
            if isinstance(raw_plan,dict) and isinstance(raw_plan.get('items'),list):
                for item in raw_plan['items']:
                    if isinstance(item,dict) and isinstance(item.get('metrics'),list):
                        item['metrics']=[m.get('metric') if isinstance(m,dict) and isinstance(m.get('metric'),str) else m for m in item['metrics']]
            plan=AnalysisPlan.model_validate(raw_plan)
            if len(plan.requested_scopes)==1 and plan.requested_scopes[0]==execution_context.subject_scope:
                plan.requested_scopes=[]
            if (plan.plan_id,plan.version)!=(execution_context.plan_id,execution_context.plan_version):raise ValueError('Model changed plan identity')
            return plan
        finally:run_budget.stop()

    def execute_analysis_plan(self, plan, execution_context, access_scope, engine, *, run_budget=None, cancel_event=None, prior_results=None, only_item_id=None):
        from .analysis_executor import AnalysisExecutor, RunBudget
        from ..mcp_runtime import LocalMcpClient, create_local_mcp_server
        from ..security import AccessScope
        from ..models import AnalysisExecutionContext
        import time
        context=AnalysisExecutionContext.model_validate(execution_context)
        scope=AccessScope.from_dict(access_scope) if isinstance(access_scope,dict) else access_scope
        if scope.user_id!=context.user_id or 'admin' not in scope.roles:raise PermissionError('Analysis requires matching administrator identity')
        configured=getattr(getattr(self.model_client,"config",None),"analysis_budget",context.budget)
        budget=run_budget or RunBudget(configured)
        if cancel_event is not None:budget.cancelled=cancel_event
        def generate(item,plan,context,catalog,dependencies):
            deadline=time.monotonic()+min(budget.item_seconds,max(0,budget.remaining()))
            payload=dict(item=item.model_dump(),plan_id=plan.plan_id,relations=catalog,dependency_results=dependencies)
            answer=self._analysis_model(deadline).chat_json(self.skill.instructions+"\n当前是计划项SQL模式，只返回 {sql: 一条只读SQL}。仅使用本项relations中的受控关系，不使用原始表；不得把比较期混入主体合计。",
                      json.dumps(payload,ensure_ascii=False))
            return answer['sql']
        executor=AnalysisExecutor(sql_provider=generate,
            mcp_factory=lambda ctx,control:LocalMcpClient(create_local_mcp_server(engine,scope,ctx,control)),run_budget=budget)
        return executor.execute_plan(plan,context,prior_results=prior_results,only_item_id=only_item_id)
