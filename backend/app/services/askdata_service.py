from __future__ import annotations

import uuid
from typing import Any

from langgraph.types import Command

from ..config import settings
from ..database import SCHEMA
from ..errors import ClarificationExpiredError, PipelineStageError
from ..model_client import ModelClient
from ..models import QueryResult, AnalysisContext, AnalysisExecutionContext, AnalysisPlan, AnalysisScope, AnalysisBudget
from .analysis_confirmations import AnalysisConfirmations, ConfirmationConflict
from datetime import datetime, timezone
from ..retrieval import SchemaIndex
from ..security import AccessController
from ..workflows.query_graph import QueryWorkflow
from .memory_store import MemoryStore
from .session_context import SessionContext


class AnalysisContextInvalid(ValueError):
    pass


class AnalysisDataUnavailable(RuntimeError):
    pass


class AskDataService:
    """查询服务入口，负责会话管理和工作流调用。"""

    def __init__(
        self,
        model_client: ModelClient | None = None,
        schema_index: SchemaIndex | None = None,
    ) -> None:
        self.model_client = model_client or ModelClient(settings)
        self.schema_index = schema_index or SchemaIndex(self.model_client, settings)
        self.config = self.schema_index.config
        self.access_controller = AccessController()
        self.context = SessionContext(self.model_client, self.config)
        self.memories = MemoryStore(limit=self.config.max_saved_memories)
        self.workflow = QueryWorkflow(self.model_client, self.schema_index, self.config)
        self.analysis_confirmations = AnalysisConfirmations(self._validate_confirmation_scope)
        self.tasks = self.context.tasks
        self.session_tasks = self.context.session_tasks

    def submit(self, query: str, session_id: str, workspace: dict[str, Any] | None = None, user_id: str | None = None) -> QueryResult:
        scope = self.access_controller.resolve(user_id)
        scoped_id = f"{scope.user_id}:{session_id}"
        with self.context.session_lock(scoped_id):
            if scoped_id in self.context.deleted_sessions:
                raise ValueError("对话已删除，请新建对话")
            return self._submit(query, session_id, workspace, user_id)

    def _submit(
        self,
        query: str,
        session_id: str,
        workspace: dict[str, Any] | None = None,
        user_id: str | None = None,
    ) -> QueryResult:
        normalized = query.strip()
        access_scope = self.access_controller.resolve(user_id)
        scoped_session_id = f"{access_scope.user_id}:{session_id}"
        pending = self.context.latest_pending(scoped_session_id)
        if pending and pending.get("user_id") == access_scope.user_id:
            option_id = self.context.match_clarification(normalized, pending["result"])
            if option_id:
                return self.clarify(
                    pending["result"].task_id,
                    option_id,
                    user_message=normalized,
                    user_id=access_scope.user_id,
                )

        task_id = uuid.uuid4().hex[:12]
        resolved_workspace = self.context.normalize_workspace(workspace)
        if workspace is None:
            archived = self.context.archive.conversation_detail(access_scope.user_id, session_id) if self.context.archive.enabled else None
            if archived:
                resolved_workspace = self.context.normalize_workspace(archived.get("workspace"))
            else:
                for previous_id in reversed(self.context.session_tasks.get(scoped_session_id, [])):
                    previous = self.context.tasks[previous_id]["workspace"].get("analysis_context")
                    if previous:
                        resolved_workspace["analysis_context"] = previous
                        break
        if resolved_workspace.get("analysis_context"):
            resolved_workspace["analysis_context"] = self.validate_analysis_context(resolved_workspace["analysis_context"], access_scope.user_id)
        self.analysis_confirmations.invalidate_session(scoped_session_id)
        if isinstance(self.workflow,QueryWorkflow):self.workflow.invalidate_analysis_session(scoped_session_id)
        self.context.archive.save_message(
            scoped_session_id,
            "user",
            normalized,
            task_id=task_id,
        )
        try:
            result = self.workflow.invoke(
                self._payload(
                    task_id,
                    normalized,
                    scoped_session_id,
                    resolved_workspace,
                    access_scope.public(),
                ),
                task_id,
            )
        except PipelineStageError as exc:
            result = QueryResult(
                task_id=task_id,
                status="failed",
                route="data_qa" if exc.stage == "qa_answer" else "database_query",
                message=f"处理停止：{exc.stage}失败",
                analysis=exc.message,
                route_reason="未使用本地语义兜底",
                steps=[f"{exc.stage}失败，流程已停止"],
                execution_log=[{"stage": exc.stage, "success": False, "error": exc.message}],
                workflow_mode="failed_explicitly",
            )
        if result.status == "completed" and result.route == "database_query" and not result.query_results:
            result.queried_at = datetime.now(timezone.utc)
            result.effective_analysis_context = AnalysisContext.model_validate(resolved_workspace["analysis_context"]) if resolved_workspace.get("analysis_context") else None
        if result.execution_status in {"completed","partial","failed","cancelled","expired"}:
            self.analysis_confirmations.invalidate_session(scoped_session_id)
        self.context.remember(
            scoped_session_id,
            result,
            normalized,
            resolved_workspace,
            access_scope.user_id,
        )
        if result.execution_status=="waiting_confirmation" and result.analysis_plan and result.analysis_plan.requested_scopes:
            try:
                result=self.request_analysis_confirmation(task_id,result.analysis_plan,result.analysis_plan.requested_scopes,access_scope.user_id)
            except (ValueError,PermissionError,AnalysisDataUnavailable) as exc:
                self.workflow.invalidate_analysis_session(scoped_session_id)
                result.status='completed' if any(r.status=='succeeded' for r in result.query_results) else 'failed'
                result.execution_status='partial' if result.status=='completed' else 'failed'
                result.completeness='partial' if result.status=='completed' else 'none'
                result.message='范围申请被拒绝；保留已成功结果'
                result.analysis=str(exc)
            self.context.remember(scoped_session_id,result,normalized,resolved_workspace,access_scope.user_id)
        self.context.archive.save_message(
            scoped_session_id,
            "assistant",
            result.analysis or result.message,
            task_id=task_id,
            metadata={"route": result.route, "status": result.status},
        )
        return result

    def clarify(self, task_id: str, option_id: str, user_message: str | None = None, user_id: str | None = None) -> QueryResult:
        task = self.tasks.get(task_id)
        if task is None:
            raise KeyError(task_id)
        with self.context.session_lock(task["session_id"]):
            return self._clarify(task_id, option_id, user_message, user_id)

    def _clarify(
        self,
        task_id: str,
        option_id: str,
        user_message: str | None = None,
        user_id: str | None = None,
    ) -> QueryResult:
        task = self.tasks.get(task_id)
        if not task:
            raise KeyError(task_id)
        access_scope = self.access_controller.resolve(user_id)
        if task.get("user_id", AccessController.DEFAULT_USER) != access_scope.user_id:
            raise PermissionError("无权访问该查询任务")
        current: QueryResult = task["result"]
        if current.status == "waiting_clarification" and task.get("restored"):
            raise ClarificationExpiredError("澄清流程已失效，请重新提交原问题")
        if not current.clarification or option_id not in {item.id for item in current.clarification.options}:
            raise ValueError(option_id)
        option = next(item for item in current.clarification.options if item.id == option_id)
        self.context.archive.save_message(
            task["session_id"],
            "user",
            user_message or option.label,
            task_id=task_id,
            metadata={"type": "clarification", "option_id": option_id},
        )
        result = self.workflow.invoke(Command(resume={"option_id": option_id}), task_id)
        if result.status == "completed" and result.route == "database_query":
            result.queried_at = datetime.now(timezone.utc)
            raw_context = task["workspace"].get("analysis_context")
            result.effective_analysis_context = AnalysisContext.model_validate(raw_context) if raw_context else None
        self.context.remember(
            task["session_id"],
            result,
            task["query"],
            task["workspace"],
            access_scope.user_id,
        )
        self.context.archive.save_message(
            task["session_id"],
            "assistant",
            result.analysis or result.message,
            task_id=task_id,
            metadata={"route": result.route, "status": result.status},
        )
        return result

    def _validate_confirmation_scope(self, user_id, scope):
        raw = dict(version=1,source="dashboard",region=scope.region,
                   period_start=scope.period_start.isoformat(),period_end_exclusive=scope.period_end_exclusive.isoformat(),
                   timezone="Asia/Shanghai",metric="net_cash_receipts",metric_version=1)
        self.validate_analysis_context(raw,user_id)

    def _confirmation_task(self, task_id, user_id, allow_terminal=False):
        self.get_task(task_id,user_id)
        task=self.tasks[task_id]
        if task.get("restored") or task["session_id"] in self.context.deleted_sessions:
            raise ConfirmationConflict("范围确认已失效，请重新发起分析")
        if task["result"].execution_status in {"completed","partial","failed"} or task["result"].status=="completed" and task["result"].execution_status is None or (not allow_terminal and task["result"].execution_status in {"cancelled","expired"}):
            raise ConfirmationConflict("本轮已结束，请重新发起分析")
        return task

    def request_analysis_confirmation(self, task_id, plan, requested_scopes, user_id, default_context_version=1):
        """Internal planner entry; no route accepts arbitrary client scope grants."""
        task=self._confirmation_task(task_id,user_id)
        with self.context.session_lock(task["session_id"]):
            task=self._confirmation_task(task_id,user_id)
            plan=AnalysisPlan.model_validate(plan)
            if isinstance(self.workflow,QueryWorkflow) and self.workflow.has_pending_analysis(task_id) and not self.workflow.matches_analysis_plan(task_id,plan):
                raise ConfirmationConflict("计划内容或版本已变化，请重新发起分析并确认")
            default=AnalysisContext.model_validate(task["workspace"]["analysis_context"])
            execution=AnalysisExecutionContext(user_id=user_id,session_id=task["session_id"],turn_id=task_id,
                plan_id=plan.plan_id,plan_version=plan.version,default_context_version=default_context_version,
                budget=getattr(getattr(self,"config",None),"analysis_budget",AnalysisBudget()),
                default_context=default,subject_scope=dict(scope_id="subject",role="subject",region=default.region,
                    period_start=default.period_start,period_end_exclusive=default.period_end_exclusive,purpose="默认分析主体"))
            if task["result"].execution_context is not None:
                execution=task["result"].execution_context.model_copy(deep=True)
            record=self.analysis_confirmations.request(execution,plan,requested_scopes)
            task["confirmation_context"]=execution
            task["result"].analysis_plan=plan
            return self._confirmation_result(task,record)

    def _confirmation_result(self, task, record):
        result=task["result"]
        result.confirmation=record
        result.execution_context=task["confirmation_context"].model_copy(deep=True)
        result.execution_status=record.status
        result.status="failed" if record.status in {"cancelled","expired"} else "waiting_clarification"
        result.completeness=("partial" if any(r.status=="succeeded" for r in result.query_results) else "none") if result.status=="failed" else "waiting"
        result.requested_analysis_context=task["confirmation_context"].default_context
        if record.status in {'cancelled','expired'}:
            for missing in result.missing_items:
                if missing.status=='waiting_confirmation':
                    missing.status='cancelled' if record.status=='cancelled' else 'unauthorized'
                    missing.reason='范围申请已取消' if record.status=='cancelled' else '范围确认已过期'
            for item in result.query_results:
                if item.status=='unauthorized' and record.status=='cancelled':item.status='cancelled'
        result.message={"waiting_confirmation":"请确认本轮额外读取范围","approved":"范围已确认，等待本轮执行","cancelled":"已取消范围申请","expired":"范围确认已失效，请重新发起"}[record.status]
        return result.model_copy(deep=True)

    def analysis_confirmation(self, task_id, user_id, decision=None):
        self.get_task(task_id,user_id)
        task=self.tasks[task_id]
        final=task['result']
        if decision is not None and decision.decision=='confirm' and final.execution_status in {'completed','partial','failed'} and final.confirmation and final.confirmation.status=='approved' and decision.confirmation_id==final.confirmation.confirmation_id and final.analysis_plan and decision.plan_version==final.analysis_plan.version:
            return final.model_copy(deep=True)
        task=self._confirmation_task(task_id,user_id,allow_terminal=True)
        with self.context.session_lock(task["session_id"]):
            latest=self.get_task(task_id,user_id)
            if decision is not None and decision.decision=='confirm' and latest.execution_status in {'completed','partial','failed'} and latest.confirmation and latest.confirmation.status=='approved' and decision.confirmation_id==latest.confirmation.confirmation_id and latest.analysis_plan and decision.plan_version==latest.analysis_plan.version:
                return latest.model_copy(deep=True)
            task=self._confirmation_task(task_id,user_id,allow_terminal=True)
            execution=task.get("confirmation_context")
            if execution is None:raise ConfirmationConflict("没有有效范围申请，请重新发起")
            current=task["workspace"].get("analysis_context")
            if self.context.archive.enabled:
                archived=self.context.archive.conversation_detail(user_id,task["session_id"].split(":",1)[1])
                if archived:current=archived["workspace"].get("analysis_context")
            if current is None or AnalysisContext.model_validate(current)!=execution.default_context:
                self.analysis_confirmations.invalidate_session(task["session_id"])
                raise ConfirmationConflict("默认分析条件已变化，请重新发起")
            record=(self.analysis_confirmations.decide(execution,decision,task["result"].analysis_plan)
                    if decision else self.analysis_confirmations.read(execution,task["result"].analysis_plan))
            if task["result"].execution_status=="running" and record.status=="approved":
                return task["result"].model_copy(deep=True)
            result=self._confirmation_result(task,record)
            pending=isinstance(self.workflow,QueryWorkflow) and self.workflow.has_pending_analysis(task_id)
            if decision is not None and decision.decision=='confirm' and record.status=='approved' and pending:
                grant=self.claim_analysis_confirmation(task_id,user_id)
                result=self.workflow.resume_analysis(task_id,grant,record)
                self.analysis_confirmations.invalidate_session(task['session_id'])
                self.context.remember(task['session_id'],result,task['query'],task['workspace'],user_id)
            elif record.status in {'cancelled','expired'} and pending:
                self.workflow.invalidate_analysis_session(task['session_id'])
                self.context.remember(task['session_id'],result,task['query'],task['workspace'],user_id)
            return result

    def claim_analysis_confirmation(self, task_id, user_id):
        self.analysis_confirmation(task_id,user_id)
        task=self.tasks[task_id]
        with self.context.session_lock(task["session_id"]):
            task=self._confirmation_task(task_id,user_id)
            grant=self.analysis_confirmations.claim(task["confirmation_context"],task["result"].confirmation.confirmation_id,task["result"].analysis_plan)
            task["result"].execution_context=grant.model_copy(deep=True)
            task["result"].execution_status="running"
            return grant

    def retry_analysis_item(self,task_id,item_id,user_id,plan_version,result_version):
        self.get_task(task_id,user_id)
        task=self.tasks[task_id]
        with self.context.session_lock(task['session_id']):
            current=self.get_task(task_id,user_id)
            task=self.tasks[task_id]
            if task.get('restored') or task['session_id'] in self.context.deleted_sessions:
                raise ConfirmationConflict('重试授权已失效，请重新发起分析')
            if not current.analysis_plan or current.analysis_plan.version!=plan_version or not current.execution_context:
                raise ConfirmationConflict('计划版本已变化')
            item=next((r for r in current.query_results if r.item_id==item_id),None)
            if not item:raise KeyError(item_id)
            # Same stale request returns existing result without running it again.
            if item.result_version>result_version:return current.model_copy(deep=True)
            if item.result_version!=result_version or item.status not in {'failed','timeout','budget_exhausted'}:
                raise ConfirmationConflict('结果版本或状态不允许重试')
            default=current.execution_context.default_context
            persisted=self.context.archive.conversation_detail(user_id,task['session_id'].split(':',1)[1]) if self.context.archive.enabled else None
            raw=persisted['workspace'].get('analysis_context') if persisted else task['workspace'].get('analysis_context')
            if not raw or AnalysisContext.model_validate(raw)!=default:raise ConfirmationConflict('默认条件已变化')
            self.validate_analysis_context(default.model_dump(mode='json'),user_id)
            try:
                result=self.workflow.retry_analysis_item(task_id,item_id,current.execution_context,self.access_controller.resolve(user_id).public())
            except ValueError as exc:raise ConfirmationConflict(str(exc)) from exc
            result.result_history=[*current.result_history,item.model_copy(deep=True)]
            result.analysis += ' 各项查询时间可能不同，不代表同一快照。'
            self.context.remember(task['session_id'],result,task['query'],task['workspace'],user_id)
            return result

    def save_conversation_workspace(self,user_id,session_id,workspace):
        scoped=f"{user_id}:{session_id}"
        with self.context.session_lock(scoped):
            before=self.context.archive.conversation_detail(user_id,session_id)
            saved=self.context.archive.save_workspace(user_id,session_id,workspace)
            if saved and before and before["workspace"].get("analysis_context")!=workspace.get("analysis_context"):
                self.analysis_confirmations.invalidate_session(scoped)
                if isinstance(self.workflow,QueryWorkflow):self.workflow.invalidate_analysis_session(scoped)
            return saved

    def delete_conversation(self,user_id,session_id):
        with self.context.session_lock(f"{user_id}:{session_id}"):
            deleted=self.context.delete_conversation(user_id,session_id)
            if deleted:
                self.analysis_confirmations.invalidate_session(f"{user_id}:{session_id}")
                if isinstance(self.workflow,QueryWorkflow):self.workflow.invalidate_analysis_session(f"{user_id}:{session_id}")
            return deleted

    def validate_analysis_context(self, raw: dict[str, Any], user_id: str) -> dict[str, Any]:
        scope = self.access_controller.resolve(user_id)
        if "admin" not in scope.roles:
            raise PermissionError("经营分析条件仅供管理员使用")
        try:
            context = AnalysisContext.model_validate(raw)
        except ValueError as error:
            raise AnalysisContextInvalid(str(error)) from error
        try:
            from ..demo_data_lifecycle import require_ready_dataset
            require_ready_dataset(self.workflow.database_engine.database_root / "askdata_mock")
            with self.workflow.database_engine.connect("askdata_mock") as connection:
                known = connection.execute(
                    "SELECT 1 FROM (SELECT region FROM cashflow_events UNION SELECT region FROM sales_targets) WHERE region = ? LIMIT 1",
                    [context.region],
                ).fetchone()
        except Exception as error:
            raise AnalysisDataUnavailable("经营数据暂不可用，请检查演示数据状态") from error
        if not known:
            raise AnalysisContextInvalid("未知分析地区")
        return context.model_dump(mode="json")

    def search_schema(
        self,
        query: str,
        threshold: float | None = None,
        user_id: str | None = None,
    ) -> dict[str, Any]:
        prepared = self.workflow.preprocessor.prepare(query, "")
        extraction = prepared.retrieval
        retrieval = self.schema_index.retrieve(
            query,
            retrieval_terms=extraction.retrieval_terms,
            threshold=threshold,
            access_scope=self.access_controller.resolve(user_id),
        )
        retrieval["extraction"] = extraction.public()
        retrieval["schema_graph"] = self.workflow.graph_builder.build(
            retrieval["hits"],
            self.access_controller.resolve(user_id),
        )
        return retrieval

    def rebuild_schema_index(self) -> dict[str, Any]:
        self.schema_index.ensure_built(force=True)
        return self.schema_index.status()

    def get_task(self, task_id: str, user_id: str | None = None) -> QueryResult:
        if task_id not in self.tasks:
            raise KeyError(task_id)
        scope = self.access_controller.resolve(user_id)
        if self.tasks[task_id].get("user_id", AccessController.DEFAULT_USER) != scope.user_id:
            raise PermissionError("无权访问该查询任务")
        return self.tasks[task_id]["result"]

    def save_memory(self, task_id: str, user_id: str | None = None) -> None:
        task = self.tasks.get(task_id)
        if not task or task["result"].status != "completed":
            raise KeyError(task_id)
        scope = self.access_controller.resolve(user_id)
        if task.get("user_id", AccessController.DEFAULT_USER) != scope.user_id:
            raise PermissionError("无权保存该查询结果")
        result: QueryResult = task["result"]
        self.memories.save_result(
            task_id,
            task["query"],
            result.analysis or result.message,
            result.result_title or "查询结果",
            result.columns,
            result.rows,
            scope.user_id,
        )
        result.saved = True

    def save_field_memory(
        self,
        table_id: str,
        name: str,
        label: str,
        field_type: str,
        user_id: str | None = None,
    ) -> None:
        scope = self.access_controller.resolve(user_id)
        table = next((item for item in SCHEMA if item["id"] == table_id), None)
        database = str(table.get("database") or "askdata_mock") if table else ""
        if not table or not scope.allows_table(database, table_id):
            raise PermissionError("无权保存该字段")
        if not any(field["name"] == name for field in table["fields"]):
            raise ValueError("字段不存在")
        self.memories.save_field(table_id, name, label, field_type, scope.user_id)

    def delete_memory(self, memory_id: str, user_id: str | None = None) -> None:
        scope = self.access_controller.resolve(user_id)
        self.memories.delete(
            memory_id,
            scope.user_id,
            include_all="admin" in scope.roles,
        )

    def list_memories(self, user_id: str | None = None) -> list[dict[str, Any]]:
        scope = self.access_controller.resolve(user_id)
        return self.memories.list(
            scope.user_id,
            include_all="admin" in scope.roles,
        )

    def list_mcp_tools(self, user_id: str | None = None) -> list[dict[str, Any]]:
        """返回与模型看到的内容一致的MCP工具定义。"""
        scope = self.access_controller.resolve(user_id)
        return self.workflow.mcp_client(scope.public()).list_tools()

    def list_skills(self) -> list[dict[str, Any]]:
        """返回当前启用的应用级Skill配置。"""
        return self.workflow.skills.list()

    def visible_schema(self, user_id: str | None = None) -> list[dict[str, Any]]:
        return self.access_controller.filter_schema(
            self.access_controller.resolve(user_id)
        )

    def status(self) -> dict[str, Any]:
        return {
            **self.config.public_status(),
            "workflow_engine": "langgraph",
            "human_in_the_loop": "interrupt+checkpointer",
            "mcp": {
                "transport": "in_process",
                "tool_count": len(self.list_mcp_tools()),
            },
            "skills": [item["name"] for item in self.list_skills()],
            "schema_index": self.schema_index.status(),
        }

    def _payload(
        self,
        task_id: str,
        query: str,
        session_id: str,
        workspace: dict[str, Any],
        access_scope: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        analysis_context, analysis_sources = self.context.analysis_context(session_id, workspace)
        if workspace.get("analysis_context"):
            import json
            analysis_context = json.dumps(workspace["analysis_context"], ensure_ascii=False)
            analysis_sources = []
        return {
            "task_id": task_id,
            "query": query,
            "session_id": session_id,
            "workspace": self.context.query_workspace(workspace),
            "access_scope": access_scope or self.access_controller.resolve(None).public(),
            "route_context": self.context.route_context(session_id, workspace),
            "routing_evidence": self.context.routing_evidence(session_id),
            "short_term_context": self.context.short_term_context(session_id),
            "recent_result_context": self.context.recent_result_context(session_id),
            "analysis_context": analysis_context,
            "analysis_sources": analysis_sources,
            "tool_facts": {},
            "execution_log": [],
            "tool_calls": [],
            "clarification": None,
        }

    _normalize_workspace = staticmethod(SessionContext.normalize_workspace)
    _query_workspace = staticmethod(SessionContext.query_workspace)
