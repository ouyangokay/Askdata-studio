"""Dependency-aware bounded execution; only the trusted MCP factory executes SQL."""
import json
import queue
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import uuid4
from ..models import AnalysisPlan, AnalysisExecutionContext, AnalysisBudget, AnalysisItemResult, MissingAnalysisItem
from .analysis_scope import analysis_relation_catalog
from .analysis_sql_guard import validate_analysis_sql, AnalysisSqlRejected


class ExecutionStopped(RuntimeError):
    def __init__(self,status,message):super().__init__(message);self.status=status


class ExecutionControl:
    """Interrupt an owned DuckDB connection; workers cannot publish late results."""
    def __init__(self,deadline):
        self.deadline=deadline;self.stopped=threading.Event();self.connection=None;self.lock=threading.Lock()
    def check(self):
        if self.stopped.is_set() or time.monotonic()>=self.deadline:raise RuntimeError('Execution cancelled or timed out')
    def attach(self,connection):
        with self.lock:self.check();self.connection=connection
    def detach(self):
        with self.lock:self.connection=None
    def cancel(self):
        with self.lock:
            self.stopped.set()
            if self.connection is not None:
                try:self.connection.interrupt()
                except Exception:pass


class RunBudget:
    """One instance per round, shared by planning, execution and item retries."""
    def __init__(self,limits=None):
        self.limits=AnalysisBudget.model_validate(limits or {}).model_copy(deep=True)
        self.database_calls=0;self.model_calls=0;self.spent=0.;self.started=None
        self.item_seconds=self.limits.item_timeout_seconds
        self.cancelled=threading.Event();self.lock=threading.RLock();self.attempts={}
    def start(self):
        with self.lock:
            if self.started is not None:raise ValueError('A round cannot execute concurrently')
            self.started=time.monotonic()
    def stop(self):
        with self.lock:
            if self.started is not None:self.spent+=time.monotonic()-self.started;self.started=None
    def remaining(self):
        elapsed=self.spent+(time.monotonic()-self.started if self.started is not None else 0)
        return self.limits.active_timeout_seconds-elapsed
    def consume(self,kind):
        with self.lock:
            if self.cancelled.is_set():raise ExecutionStopped('cancelled','Round cancelled')
            if self.remaining()<=0:raise ExecutionStopped('timeout','Active round timeout')
            name=kind+'_calls';maximum=getattr(self.limits,name)
            if getattr(self,name)>=maximum:raise ExecutionStopped('budget_exhausted',kind+' call budget exhausted')
            setattr(self,name,getattr(self,name)+1)


@dataclass
class ExecutionReport:
    query_results: list
    missing_items: list
    execution_status: str


class AnalysisExecutor:
    def __init__(self,*,sql_provider,mcp_factory,run_budget=None):
        self.sql_provider=sql_provider;self.mcp_factory=mcp_factory
        self.budget=run_budget or RunBudget();self._control=None
    def cancel(self):
        self.budget.cancelled.set()
        if self._control:self._control.cancel()
    def _bounded(self,operation,deadline,control):
        if self.budget.cancelled.is_set():raise ExecutionStopped('cancelled','Round cancelled')
        output=queue.Queue(maxsize=1)
        def worker():
            try:
                if self.budget.cancelled.is_set():raise ExecutionStopped('cancelled','Round cancelled')
                control.check();output.put((True,operation()))
            except Exception as exc:output.put((False,exc))
        threading.Thread(target=worker,daemon=True).start()
        while True:
            if self.budget.cancelled.is_set():control.cancel();raise ExecutionStopped('cancelled','Round cancelled')
            if time.monotonic()>=deadline:control.cancel();raise ExecutionStopped('timeout','Item or round timeout')
            try:
                ok,value=output.get(timeout=min(.02,max(.001,deadline-time.monotonic())))
                if self.budget.cancelled.is_set() or time.monotonic()>=deadline:continue
                if not ok:raise value
                return value
            except queue.Empty:pass
    def call_model(self,operation,deadline,control):
        self.budget.consume('model')
        return self._bounded(operation,deadline,control)
    def execute_plan(self,plan,execution_context,prior_results=None,only_item_id=None):
        plan=AnalysisPlan.model_validate(plan.model_dump() if isinstance(plan,AnalysisPlan) else plan)
        context=AnalysisExecutionContext.model_validate(execution_context.model_dump() if isinstance(execution_context,AnalysisExecutionContext) else execution_context)
        if (plan.plan_id,plan.version)!=(context.plan_id,context.plan_version):raise ValueError('Plan does not match execution context')
        # Apply the lower of configured and server-bound limits, never reset counters.
        for field in AnalysisBudget.model_fields:
            if getattr(self.budget.limits,field)>getattr(context.budget,field):
                setattr(self.budget.limits,field,getattr(context.budget,field))
        self.budget.item_seconds=min(self.budget.item_seconds,self.budget.limits.item_timeout_seconds)
        context.budget=self.budget.limits.model_copy(deep=True)
        catalog=analysis_relation_catalog(context)
        by_id={item.item_id:item for item in plan.items}
        results={}
        for previous in prior_results or []:
            previous=AnalysisItemResult.model_validate(previous)
            if previous.item_id in by_id and (previous.status in {'succeeded','failed','timeout','budget_exhausted'} or only_item_id is not None and previous.item_id != only_item_id):
                item=by_id[previous.item_id]
                if previous.scope_ids!=item.scope_ids or previous.purpose!=item.purpose:
                    raise ValueError('Prior result does not belong to the frozen plan')
                results[previous.item_id]=previous.model_copy(deep=True)
        missing=[MissingAnalysisItem(item_id=r.item_id,purpose=r.purpose,status='waiting_confirmation' if r.status=='unauthorized' else r.status,reason=r.diagnostic.message if r.diagnostic else 'Earlier item failed') for r in results.values() if r.status!='succeeded']
        pending=[item for item in plan.items if item.item_id not in results]
        self.budget.start()
        try:
            while pending:
                item=next(i for i in pending if all(dep in results for dep in i.depends_on));pending.remove(item)
                key=(plan.plan_id,plan.version,item.item_id)
                attempt=self.budget.attempts.get(key,0)+1
                self.budget.attempts[key]=attempt
                known={m['scope_id'] for m in catalog.values()}
                status=None;reason=None;sql=None;diagnostic=None
                if self.budget.cancelled.is_set():status,reason='cancelled','Round cancelled'
                elif not set(item.scope_ids)<=known:status,reason='unauthorized','Scope awaits confirmation'
                elif any(results[dep].status!='succeeded' for dep in item.depends_on):status,reason='skipped','Dependency did not succeed'
                if status is None:
                    deadline=time.monotonic()+min(self.budget.item_seconds,max(0,self.budget.remaining()))
                    control=ExecutionControl(deadline);self._control=control
                    selected={name:meta for name,meta in catalog.items() if meta['scope_id'] in item.scope_ids}
                    stage='model'
                    try:
                        sql=self.call_model(lambda:self.sql_provider(item,plan,context,selected,[results[d].model_dump(mode='json') for d in item.depends_on]),deadline,control)
                        if not isinstance(sql,str):raise ValueError('SQL provider must return a SQL string')
                        stage='database'
                        self.budget.consume('database')
                        verified=validate_analysis_sql(sql,context,selected)
                        # Factory is server-owned and must bind Task-04 execution_context/control.
                        response=self._bounded(lambda:self.mcp_factory(context,control).call_tool('query_askdata_mock',{'sql':verified['sql']}),deadline,control)
                        if not response.get('success'):
                            diagnostic=response.get('diagnostic');raise RuntimeError(response.get('error') or 'Database execution failed')
                        columns=response.get('column_metadata') or verified['columns']
                        results[item.item_id]=AnalysisItemResult(item_id=item.item_id,purpose=item.purpose,status='succeeded',scope_ids=item.scope_ids,
                            sql=response.get('sql') or verified['sql'],columns=columns,rows=response.get('rows') or [],truncated=bool(response.get('truncated')),
                            evidence_id=uuid4().hex,queried_at=datetime.now(timezone.utc),
                            dependency_evidence_ids=[results[d].evidence_id for d in item.depends_on],attempt=attempt,result_version=attempt)
                        continue
                    except ExecutionStopped as exc:status,reason=exc.status,str(exc)
                    except AnalysisSqlRejected as exc:status,reason,diagnostic='failed',str(exc),exc.diagnostic
                    except Exception as exc:
                        status,reason='failed',str(exc)
                        diagnostic=diagnostic or dict(stage='analysis_'+stage,code='model_error' if stage=='model' else 'execution_error',message=reason,rejected_sql=sql)
                    finally:self._control=None
                diagnostic=diagnostic or dict(stage='analysis_executor',code={'skipped':'dependency_failed','unauthorized':'scope_denied'}.get(status,status),message=reason,rejected_sql=sql)
                results[item.item_id]=AnalysisItemResult(item_id=item.item_id,purpose=item.purpose,status=status,scope_ids=item.scope_ids,sql=sql,diagnostic=diagnostic,attempt=attempt,result_version=attempt)
                missing.append(MissingAnalysisItem(item_id=item.item_id,purpose=item.purpose,status='waiting_confirmation' if status=='unauthorized' else status,reason=reason))
        finally:self.budget.stop()
        ordered=[results[i.item_id] for i in plan.items]
        successes=sum(r.status=='succeeded' for r in ordered)
        state=('cancelled' if self.budget.cancelled.is_set() else 'waiting_confirmation' if any(m.status=='waiting_confirmation' for m in missing) else 'partial' if successes and missing else 'completed' if successes else 'failed')
        return ExecutionReport(ordered,missing,state)


class BudgetedModelClient:
    """Use inside a bounded graph phase; count actual HTTP requests for ModelClient."""
    def __init__(self, original, budget, control):
        from ..model_client import ModelClient
        from dataclasses import replace
        self.original=original;self.budget=budget;self.control=control
        self.config=getattr(original,'config',None)
        self.enabled=getattr(original,'enabled',True)
        if type(original) is ModelClient:
            parent=self
            class BoundedHttpModel(ModelClient):
                def _post(self,url,payload):
                    parent.control.check();parent.budget.consume('model')
                    self.config=replace(self.config,max_retries=0,timeout=max(.001,min(self.config.timeout,parent.control.deadline-time.monotonic())))
                    result=super()._post(url,payload)
                    parent.control.check();return result
            self.target=BoundedHttpModel(replace(original.config,max_retries=0))
            self.http_counted=True
        else:self.target=original;self.http_counted=False
    def __getattr__(self,name):
        target=getattr(self.target,name)
        if name not in {'chat','chat_json','embed','rerank'}:return target
        def call(*args,**kwargs):
            self.control.check()
            if not self.http_counted:self.budget.consume('model')
            result=target(*args,**kwargs)
            self.control.check();return result
        return call
