from __future__ import annotations

from typing import Any

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from ..config import Settings, settings
from ..database import SCHEMA
from ..errors import PipelineStageError
from ..mcp_runtime import LocalMcpClient, create_local_mcp_server
from ..model_client import ModelClient
from ..models import QueryResult
from ..preprocessing import RequestPreprocessor
from ..querying.duckdb_engine import DuckDbEngine
from ..querying.models import SqlExecution
from ..querying.response_generator import ResponseGenerator
from ..querying.single_database_agent import SingleDatabaseAgent
from ..retrieval import SchemaGraphBuilder, SchemaIndex
from ..security import AccessScope
from ..skills import SkillRegistry
from .result_builder import ResultBuilder
from .state import QueryState


class QueryWorkflow:
    """基于 LangGraph 的问答和数据库查询工作流。"""

    def __init__(
        self,
        model_client: ModelClient,
        schema_index: SchemaIndex,
        config: Settings | None = None,
    ) -> None:
        self.model_client = model_client
        self.schema_index = schema_index
        self.config = config or settings
        self.preprocessor = RequestPreprocessor(model_client)
        self.skills = SkillRegistry()
        self.graph_builder = SchemaGraphBuilder()
        self.database_engine = DuckDbEngine()
        self.single_database_agent = SingleDatabaseAgent(
            model_client,
            self.mcp_client,
            self.skills.get("database_query"),
            self.config.mcp_max_tool_calls,
        )
        self.response_generator = ResponseGenerator(
            model_client,
            self.config,
            self.skills.get("data_qa"),
        )
        self._analysis_runs = {}
        self.checkpointer = InMemorySaver()
        self.graph = self._compile()

    def mcp_client(self, access_scope: dict[str, Any]) -> LocalMcpClient:
        scope = AccessScope.from_dict(access_scope)
        return LocalMcpClient(create_local_mcp_server(self.database_engine, scope))

    def _compile(self):
        builder = StateGraph(QueryState)
        builder.add_node("preprocess", self._preprocess)
        builder.add_node("respond_directly", self._respond_directly)
        builder.add_node("answer_qa", self._answer_qa)
        builder.add_node("retrieve_schema", self._retrieve_schema)
        builder.add_node("human_clarification", self._human_clarification)
        builder.add_node("prepare_single_database", self._prepare_single_database)
        builder.add_node("execute_single_database", self._execute_single_database)
        builder.add_node("run_multi_database", self._run_multi_database)
        builder.add_node("plan_analysis", self._plan_analysis)
        builder.add_node("run_analysis", self._run_analysis)
        builder.add_edge("plan_analysis", "run_analysis")
        builder.add_edge("run_analysis", END)
        builder.add_edge(START, "preprocess")
        builder.add_conditional_edges(
            "preprocess",
            lambda state: {
                "direct_response": "respond_directly",
                "data_qa": "answer_qa",
                "database_query": "retrieve_schema",
            }[state["intent"]["action"]],
            {
                "respond_directly": "respond_directly",
                "answer_qa": "answer_qa",
                "retrieve_schema": "retrieve_schema",
            },
        )
        builder.add_edge("respond_directly", END)
        builder.add_edge("answer_qa", END)
        builder.add_conditional_edges(
            "retrieve_schema",
            self._after_retrieval,
            {
                "plan_analysis": "plan_analysis",
                "human_clarification": "human_clarification",
                "prepare_single_database": "prepare_single_database",
                "run_multi_database": "run_multi_database",
            },
        )
        builder.add_edge("human_clarification", "retrieve_schema")
        builder.add_conditional_edges(
            "prepare_single_database",
            lambda state: "human_clarification" if state.get("clarification") else "execute_single_database",
            {
                "human_clarification": "human_clarification",
                "execute_single_database": "execute_single_database",
            },
        )
        builder.add_edge("execute_single_database", END)
        builder.add_conditional_edges(
            "run_multi_database",
            lambda state: "human_clarification" if state.get("clarification") else "end",
            {"human_clarification": "human_clarification", "end": END},
        )
        return builder.compile(checkpointer=self.checkpointer)

    @staticmethod
    def run_config(task_id: str) -> dict[str, Any]:
        return {"configurable": {"thread_id": task_id}}

    def invoke(self, payload: QueryState | Command, task_id: str) -> QueryResult:
        if isinstance(payload,dict) and (payload.get("workspace") or {}).get("analysis_context"):
            from ..models import AnalysisExecutionContext
            from ..querying.analysis_executor import RunBudget
            default=payload["workspace"]["analysis_context"]
            identity=AccessScope.from_dict(payload.get("access_scope"))
            execution=AnalysisExecutionContext(user_id=identity.user_id,session_id=payload["session_id"],turn_id=task_id,
                plan_id=task_id,plan_version=1,default_context_version=1,default_context=default,
                subject_scope=dict(scope_id="subject",role="subject",region=default["region"],period_start=default["period_start"],
                    period_end_exclusive=default["period_end_exclusive"],purpose="默认分析主体"),budget=self.config.analysis_budget)
            self._analysis_runs[task_id]=dict(context=execution,budget=RunBudget(execution.budget),results=[])
            payload={**payload,"execution_context":execution.model_dump(mode="json")}
        try:
            state = self.graph.invoke(payload, config=self.run_config(task_id))
            result=self._state_result(state, task_id)
            if result.execution_status not in {"waiting_confirmation","partial"}:self._analysis_runs.pop(task_id,None)
            return result
        except Exception:
            self._analysis_runs.pop(task_id,None)
            raise

    def has_pending_analysis(self, task_id):
        return task_id in getattr(self,"_analysis_runs",{})

    def matches_analysis_plan(self, task_id, plan):
        run=self._analysis_runs.get(task_id)
        return run is not None and run.get('plan')==plan

    def invalidate_analysis_session(self, session_id):
        for task_id,run in list(self._analysis_runs.items()):
            if run['context'].session_id==session_id:
                run['budget'].cancelled.set();self._analysis_runs.pop(task_id,None)

    def _analysis_phase(self,state,operation):
        from ..querying.analysis_executor import AnalysisExecutor,ExecutionControl,BudgetedModelClient
        import time
        run=getattr(self,"_analysis_runs",{}).get(state.get('task_id'))
        if run is None:return operation(self.model_client)
        budget=run['budget'];budget.start()
        control=ExecutionControl(time.monotonic()+min(budget.item_seconds,max(0,budget.remaining())))
        bounded=AnalysisExecutor(sql_provider=None,mcp_factory=None,run_budget=budget)
        try:
            return bounded._bounded(lambda:operation(BudgetedModelClient(self.model_client,budget,control)),control.deadline,control)
        except PipelineStageError:raise
        except Exception as exc:
            raise PipelineStageError('analysis_budget',str(exc)) from exc
        finally:budget.stop()

    def _plan_analysis(self,state):
        from ..models import AnalysisExecutionContext
        from ..querying.analysis_executor import ExecutionStopped
        execution=AnalysisExecutionContext.model_validate(state['execution_context'])
        try:
            plan=self.single_database_agent.plan_analysis(state['query'],execution,state['schema_graph'],self._analysis_runs[state['task_id']]['budget'])
            ids={s.scope_id for s in [execution.subject_scope,*execution.approved_scopes,*plan.requested_scopes]}
            if any(not set(item.scope_ids)<=ids for item in plan.items):raise ValueError('Plan contains unspecified scopes')
            if any(not any(scope.scope_id in item.scope_ids for item in plan.items) for scope in plan.requested_scopes):raise ValueError('Requested scope has no planned purpose')
            if any(s.role!='comparison' for s in plan.requested_scopes) or len(ids)!=1+len(execution.approved_scopes)+len(plan.requested_scopes):raise ValueError('Scope IDs must be unique; default subject cannot change')
            self._analysis_runs[state['task_id']]['plan']=plan
            return {'analysis_plan':plan.model_dump(mode='json')}
        except Exception as exc:raise PipelineStageError('analysis_plan',str(exc)) from exc

    def _run_analysis(self,state):
        from ..models import AnalysisExecutionContext,AnalysisPlan
        run=self._analysis_runs[state['task_id']]
        execution=AnalysisExecutionContext.model_validate(state['execution_context'])
        plan=AnalysisPlan.model_validate(state['analysis_plan'])
        report=self.single_database_agent.execute_analysis_plan(plan,execution,state['access_scope'],self.database_engine,
            run_budget=run['budget'],prior_results=run['results'])
        run['results']=report.query_results
        result=ResultBuilder.analysis_report(state,report)
        return {'query_results':[r.model_dump(mode='json') for r in report.query_results],
                'missing_items':[m.model_dump(mode='json') for m in report.missing_items],
                'execution_status':report.execution_status,'result':result.model_dump(mode='json')}

    def resume_analysis(self,task_id,execution,confirmation):
        run=self._analysis_runs.get(task_id)
        if run is None:raise ValueError('Analysis expired after restart or cancellation')
        previous=run['context']
        if (previous.user_id,previous.session_id,previous.default_context,previous.plan_id,previous.plan_version)!=(execution.user_id,execution.session_id,execution.default_context,execution.plan_id,execution.plan_version):raise PermissionError('Approval does not belong to this round')
        config=self.run_config(task_id)
        self.graph.update_state(config,{'execution_context':execution.model_dump(mode='json'),
            'confirmation':confirmation.model_dump(mode='json'),'result':{}},as_node='plan_analysis')
        try:
            state=self.graph.invoke(None,config=config)
            return self._state_result(state,task_id)
        finally:
            run=self._analysis_runs.get(task_id)
            if run and not any(r.status in {'failed','timeout','budget_exhausted'} for r in run['results']):self._analysis_runs.pop(task_id,None)

    def retry_analysis_item(self,task_id,item_id,execution,access_scope):
        run=self._analysis_runs.get(task_id)
        if not run:raise ValueError('重试状态已失效，请重新发起分析')
        plan=run['plan'];item=next((x for x in plan.items if x.item_id==item_id),None)
        if item is None:raise ValueError('计划项不存在')
        # A retry with dependencies requires a fresh, coherent dependency snapshot.
        if item.depends_on:raise ValueError('依赖结果可能过期，请重新发起完整分析')
        if item.scope_ids != [execution.subject_scope.scope_id]:raise ValueError('扩展范围重试需要重新发起并确认')
        prior=[r for r in run['results'] if r.item_id!=item_id]
        report=self.single_database_agent.execute_analysis_plan(plan,execution,access_scope,self.database_engine,run_budget=run['budget'],prior_results=prior,only_item_id=item_id)
        run['results']=report.query_results
        state=self.graph.get_state(self.run_config(task_id)).values
        state={**state,'execution_context':execution.model_dump(mode='json')}
        result=ResultBuilder.analysis_report(state,report)
        if result.completeness=='complete':self._analysis_runs.pop(task_id,None)
        return result

    def _state_result(self, state: dict[str, Any], task_id: str) -> QueryResult:
        if state.get("result"):
            return QueryResult.model_validate(state["result"])
        state = {**state, "task_id": state.get("task_id") or task_id}
        return ResultBuilder.waiting(state)

    def _preprocess(self, state: QueryState) -> dict[str, Any]:
        """生成路由、独立查询和 Schema 检索参数。"""
        context = (state.get("workspace") or {}).get("analysis_context")
        verified_evidence = {}
        if context:
            # Supplied by the service from this user's persisted results, never workspace tables.
            verified_evidence = {e["evidence_id"]: e for e in state.get("routing_evidence", [])
                                 if e.get("status") == "succeeded" and e.get("evidence_id")
                                 and (e.get("scope") == context or e.get("default_context") == context)}
            def prepare(model):
                processor=RequestPreprocessor(model) if model is not None and isinstance(self.preprocessor,RequestPreprocessor) else self.preprocessor
                return processor.prepare(state["query"], state.get("route_context", ""),
                    {"default_context":context,"evidence":list(verified_evidence.values()),"execution_context":state.get("execution_context")})
            decision = self._analysis_phase(state,prepare) if state.get('task_id') in getattr(self,'_analysis_runs',{}) else prepare(self.model_client if hasattr(self,'model_client') else None)
        else:
            decision = self.preprocessor.prepare(state["query"], state.get("route_context", ""))
        extra = {"evidence_refs": []}
        if context and decision.source != "model_unavailable_fallback":
            import re, json
            query = state["query"]
            interpreting_known = (decision.action == "data_qa" and bool(decision.required_evidence_ids)
                and all(ref in verified_evidence for ref in decision.required_evidence_ids)
                and not decision.requires_fresh_data and bool(re.search(r"解释|解读", query)))
            explicit_extension = decision.scope_intent == "extension" or (not interpreting_known and bool(re.search(r"比较|对比|环比|同比|全部地区", query))) or any(region in query and region != context["region"] for region in ("华东","华南","华北","华中","西南","西北","东北"))
            ambiguous = decision.scope_intent == "ambiguous" or bool(re.search(r"换个|其他地区|别的地区|最近|改成上个月|改为上个月", query))
            if ambiguous and not explicit_extension:
                decision.action = "direct_response"
                decision.response_type = "clarification"
                decision.response = "请明确选择希望分析的地区和起止日期；当前默认条件保持不变。"
                decision.reason = "范围修改含糊，尚未授权"
            elif explicit_extension:
                decision.action = "database_query"
                extra["scope_request"] = {"query": query, "default_context": context, "authorized": False}
            elif decision.requires_fresh_data or re.search(r"重新统计|重新查询|再次查询|重新计算|最新|新统计|统计|排名", query) and not re.search(r"解释|解读", query):
                decision.action = "database_query"
                decision.reason = "需要新数据，不能用已有结果替代"
            elif decision.action == "data_qa":
                refs = decision.required_evidence_ids
                if not refs or any(ref not in verified_evidence for ref in refs):
                    decision.action = "direct_response"
                    decision.response_type = "clarification"
                    decision.response = "没有可核验的对应查询结果。请先查询所需数据，或明确选择要解读的结果。"
                    decision.reason = "解读所需证据不存在或不匹配当前条件"
                else:
                    extra["evidence_refs"] = refs
                    extra["recent_result_context"] = json.dumps([verified_evidence[ref] for ref in refs], ensure_ascii=False)
            if decision.action == "database_query":
                decision.response = ""
                if not decision.standalone_query:
                    decision.standalone_query = query
                if not decision.retrieval.retrieval_terms:
                    decision.retrieval.retrieval_terms = [query]
        extra["scope_request"] = extra.get("scope_request")
        execution_log = list(state.get("execution_log") or [])
        if decision.source == "model_unavailable_fallback":
            execution_log.append({
                "stage": "route_fallback",
                "success": True,
                "source": decision.source,
                "action": decision.action,
                "reason": decision.reason,
            })
        return {
            **extra,
            "intent": {
                "needs_scope_confirmation": bool(extra.get("scope_request")),
                "requires_fresh_data": decision.requires_fresh_data,
                "required_evidence_ids": decision.required_evidence_ids,
                "action": decision.action,
                "confidence": decision.confidence,
                "reason": decision.reason,
                "response_type": decision.response_type,
                "source": decision.source,
            },
            "direct_response": decision.response,
            "standalone_query": decision.standalone_query,
            "rewritten": decision.rewritten,
            "extraction": decision.retrieval.public(),
            "execution_log": execution_log,
        }

    def _respond_directly(self, state: QueryState) -> dict[str, Any]:
        """返回预处理模型生成的普通回答或自然语言澄清。"""
        result = ResultBuilder.direct_response(
            state["task_id"],
            state.get("direct_response", ""),
            state["intent"],
            list(state.get("execution_log") or []),
        )
        return {
            "workflow_mode": result.workflow_mode,
            "result": result.model_dump(mode="json"),
        }

    def _answer_qa(self, state: QueryState) -> dict[str, Any]:
        contexts = [
            item for item in (
                state.get("short_term_context", ""),
                state.get("recent_result_context", ""),
                state.get("analysis_context", ""),
            ) if item
        ]
        if (state.get("workspace") or {}).get("analysis_context"):
            if not state.get("evidence_refs"):
                raise PipelineStageError("analysis_evidence", "No verified result references for interpretation")
            contexts = [state.get("recent_result_context", "")]
        if state.get('task_id') in getattr(self,'_analysis_runs',{}):
            from copy import copy
            def answer_with(model):
                generator=copy(self.response_generator);generator.model_client=model
                return generator.answer_qa(state['query'],"\n".join(contexts))
            answer=self._analysis_phase(state,answer_with)
        else:answer = self.response_generator.answer_qa(state["query"], "\n".join(contexts))
        result = ResultBuilder.qa(
            state["task_id"], answer, state["intent"], state.get("analysis_sources") or []
        )
        result.evidence_refs = list(state.get("evidence_refs") or [])
        if result.evidence_refs:
            from ..models import MissingAnalysisItem
            evidence=[e for e in state.get('routing_evidence',[]) if e.get('evidence_id') in result.evidence_refs]
            result.missing_items=[MissingAnalysisItem.model_validate(m) for e in evidence for m in e.get('missing_items',[])]
            result.completeness='partial' if any(e.get('completeness')=='partial' or e.get('missing_items') for e in evidence) else 'complete' if evidence and all(e.get('completeness')=='complete' for e in evidence) else None
            result.analysis_sources=[dict(task_id=e['task_id'],evidence_id=e['evidence_id'],title='已有查询证据',query='',columns=e.get('columns',[]),row_count=len(e.get('rows',[])),queried_at=e.get('queried_at'),scope=e.get('scope'),completeness=e.get('completeness'),missing_items=e.get('missing_items',[])) for e in evidence]
        return {
            "workflow_mode": "qa",
            "result": result.model_dump(mode="json"),
        }

    def _retrieve_schema(self,state):
        if state.get('task_id') not in getattr(self,'_analysis_runs',{}):return self._retrieve_schema_impl(state)
        from copy import copy
        def retrieve_with(model):
            workflow=copy(self);workflow.schema_index=copy(self.schema_index)
            if hasattr(workflow.schema_index,'model_client'):workflow.schema_index.model_client=model
            return workflow._retrieve_schema_impl(state)
        return self._analysis_phase(state,retrieve_with)

    def _retrieve_schema_impl(self, state: QueryState) -> dict[str, Any]:
        standalone_query = state["standalone_query"]
        from ..retrieval.service import analysis_discovery_catalog, include_analysis_relations
        analysis_context = (state.get("workspace") or {}).get("analysis_context")
        relation_catalog = (analysis_discovery_catalog(analysis_context, state.get("access_scope"), state.get("execution_context"))
                            if analysis_context else None)
        extraction = state.get("extraction") or {}
        retrieval = self.schema_index.retrieve(
            standalone_query,
            retrieval_terms=list(extraction.get("retrieval_terms") or []),
            access_scope=state.get("access_scope"),
        )
        workspace = state.get("workspace") or {}
        query_workspace = {
            "schema_fields": list(workspace.get("schema_fields") or []),
            "confirmed_schema_tables": list(workspace.get("confirmed_schema_tables") or []),
            "confirmed_parameters": dict(workspace.get("confirmed_parameters") or {}),
        }
        retrieval = self.schema_index.include_workspace(
            retrieval,
            query_workspace,
            state.get("access_scope"),
        )
        if relation_catalog is not None:
            retrieval = include_analysis_relations(retrieval, relation_catalog)
        retrieval["extraction"] = extraction
        schema_graph = self.graph_builder.build(
            retrieval["hits"],
            state.get("access_scope"),
            **({"relation_catalog": relation_catalog} if relation_catalog is not None else {}),
        )
        retrieval["schema_graph"] = schema_graph
        databases = sorted({
            str(table.get("database") or schema_graph.get("database") or "askdata_mock")
            for table in schema_graph.get("tables", [])
        })
        return {
            "standalone_query": standalone_query,
            "extraction": extraction,
            "retrieval": retrieval,
            "schema_graph": schema_graph,
            "relation_catalog": relation_catalog or {},
            "schema_context": self.graph_builder.context_text(schema_graph),
            "database_names": databases,
            "clarification": None,
            "direct_sql": "",
        }

    @staticmethod
    def _after_retrieval(state: QueryState) -> str:
        if (state.get("workspace") or {}).get("analysis_context"):
            return "plan_analysis"
        if state.get("clarification"):
            return "human_clarification"
        return "prepare_single_database" if len(state.get("database_names") or []) <= 1 else "run_multi_database"

    def _human_clarification(self, state: QueryState) -> dict[str, Any]:
        # LangGraph 将 Command(resume=...) 的值作为 interrupt 返回值。
        response = interrupt(state.get("clarification") or {})
        option_id = str(response.get("option_id") if isinstance(response, dict) else response)
        workspace = dict(state.get("workspace") or {})
        payload = state.get("clarification") or {}
        parameter = str(payload.get("parameter") or "other")
        tables = list(workspace.get("confirmed_schema_tables") or [])
        if any(table["id"] == option_id for table in SCHEMA):
            tables = list(dict.fromkeys([*tables, option_id]))
        workspace["confirmed_schema_tables"] = tables
        workspace["confirmed_parameters"] = {
            **dict(workspace.get("confirmed_parameters") or {}),
            parameter: option_id,
        }
        return {"workspace": workspace, "clarification": None, "direct_sql": "", "result": {}}

    def _prepare_single_database(self, state: QueryState) -> dict[str, Any]:
        workspace = dict(state.get("workspace") or {})
        database = (state.get("database_names") or ["askdata_mock"])[0]
        decision = self.single_database_agent.prepare(
            state["standalone_query"],
            database,
            state["schema_graph"],
            state["schema_context"],
            state["retrieval"],
            workspace,
            state.get("access_scope") or {},
        )
        if decision["action"] == "clarify":
            return {
                "workflow_mode": "single_database_agent",
                "clarification": decision["clarification"],
                "mcp_tool_trace": decision.get("tool_trace", []),
                "direct_sql": "",
            }
        execution = decision["execution"]
        return {
            "workflow_mode": "single_database_agent",
            "clarification": None,
            "mcp_execution": execution,
            "mcp_tool_trace": decision.get("tool_trace", []),
            "direct_sql": str(execution.get("sql") or ""),
            "sql_source": decision.get("source", "model"),
        }

    def _execute_single_database(self, state: QueryState) -> dict[str, Any]:
        database = (state.get("database_names") or ["askdata_mock"])[0]
        raw_execution = state.get("mcp_execution") or {}
        execution = SqlExecution(
            sql=str(raw_execution.get("sql") or state.get("direct_sql") or ""),
            success=bool(raw_execution.get("success")),
            columns=list(raw_execution.get("columns") or []),
            rows=list(raw_execution.get("rows") or []),
            error=raw_execution.get("error"),
        )
        if execution.success and (state.get("workspace") or {}).get("analysis_context"):
            from decimal import Decimal
            aliases = {"net_cash_receipts_minor": "净回款额", "payment_minor": "支付金额", "refund_minor": "退款金额", "dimension": "分析维度"}
            execution.columns = [aliases.get(column, column) for column in execution.columns]
            execution.rows = [{aliases.get(key,key): format(Decimal(value) / Decimal(100), ".2f") if key.endswith("_minor") and value is not None else value for key,value in row.items()} for row in execution.rows]
        trace = list(state.get("mcp_tool_trace") or [])
        log = [
            {
                "stage": "mcp_tool_call",
                "success": not bool(item.get("result", {}).get("error")),
                **item,
            }
            for item in trace
        ]
        log.append({
            "stage": "execute_duckdb",
            "success": execution.success,
            "error": execution.error,
            "via": "mcp",
        })
        database_call = next(
            (item for item in reversed(trace) if item.get("tool") == f"query_{database}"),
            {},
        )
        call = {
            "call_index": int(database_call.get("call_index") or 1),
            "database": database,
            "arguments": {
                "mode": "single_database_agent",
                "transport": "mcp_in_process",
                "tool_name": database_call.get("tool"),
                "schema_graph_version": state.get("schema_graph", {}).get("graph_version"),
                "sql_source": state.get("sql_source", "model"),
            },
            "sql": execution.sql,
            "success": execution.success,
            "row_count": len(execution.rows),
            "error": execution.error,
        }
        if not execution.success:
            result = ResultBuilder.failed(state, execution, log)
            return {"execution_log": log, "tool_calls": [call], "result": result.model_dump(mode="json")}
        try:
            final = self.response_generator.finalize(
                state["standalone_query"], execution, state["schema_context"],
                state.get("analysis_context", ""),
            )
        except PipelineStageError as exc:
            # 结果说明失败时仍保留已成功执行的查询结果。
            log.append({"stage": exc.stage, "success": False, "error": exc.message})
            final = {
                "valid": True,
                "reason": f"{exc.stage}失败",
                "title": "查询结果（文字说明生成失败）",
                "analysis": f"SQL已成功执行，但{exc.stage}失败：{exc.message}",
            }
        result = ResultBuilder.completed(state, [execution], execution, final, [call], log)
        return {"execution_log": log, "tool_calls": [call], "result": result.model_dump(mode="json")}

    def _run_multi_database(self, state: QueryState) -> dict[str, Any]:
        """返回尚未实现的多数据库查询结果。"""
        failure = SqlExecution(
            sql="",
            success=False,
            error="当前仅支持单库直接查询；多库 Handoff 尚未启用。",
        )
        result = ResultBuilder.failed(state, failure, [])
        return {"workflow_mode": "multi_database_pending", "result": result.model_dump(mode="json")}
