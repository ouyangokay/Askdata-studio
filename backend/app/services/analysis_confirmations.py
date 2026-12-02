"""In-memory, single-round scope confirmations. No database or workflow execution."""
from datetime import datetime, timezone, timedelta
from threading import RLock
from uuid import uuid4
from ..models import AnalysisConfirmation, AnalysisExecutionContext, AnalysisPlan, AnalysisScope


class ConfirmationConflict(ValueError):
    pass


class AnalysisConfirmations:
    def __init__(self, validate_scope, *, clock=None):
        self.validate_scope = validate_scope
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._lock = RLock()
        self._records = {}
        self._current = {}

    @staticmethod
    def _binding(context):
        return (context.user_id, context.session_id, context.turn_id, context.plan_id,
                context.plan_version, context.default_context_version,
                context.default_context.model_dump(mode='json'))

    def request(self, context, plan, scopes):
        context = AnalysisExecutionContext.model_validate(context).model_copy(deep=True)
        plan = AnalysisPlan.model_validate(plan).model_copy(deep=True)
        scopes = [AnalysisScope.model_validate(s).model_copy(deep=True) for s in scopes]
        if not scopes or (plan.plan_id,plan.version)!=(context.plan_id,context.plan_version):
            raise ConfirmationConflict('Plan or requested scopes do not match the round')
        known = {s.scope_id for s in [context.subject_scope,*context.approved_scopes]}
        for scope in scopes:
            if scope.role!='comparison' or scope.scope_id in known:
                raise ConfirmationConflict('Additional scope IDs must be distinct comparison scopes')
            known.add(scope.scope_id)
            self.validate_scope(context.user_id,scope)
        if any(not set(item.scope_ids)<=known for item in plan.items):
            raise ConfirmationConflict('Plan contains an unspecified scope')
        if any(not any(scope.scope_id in item.scope_ids for item in plan.items) for scope in scopes):
            raise ConfirmationConflict('Scope has no purpose in this plan')
        now = self.clock()
        record = AnalysisConfirmation(confirmation_id=uuid4().hex,user_id=context.user_id,
            session_id=context.session_id,turn_id=context.turn_id,plan_id=plan.plan_id,
            plan_version=plan.version,default_context_version=context.default_context_version,
            requested_scopes=scopes,created_at=now,
            expires_at=now+timedelta(seconds=context.budget.confirmation_ttl_seconds))
        with self._lock:
            self.invalidate_session(context.session_id)
            self._records[record.confirmation_id] = dict(record=record,context=context,plan=plan,claimed=False)
            self._current[context.turn_id] = record.confirmation_id
            return record.model_copy(deep=True)

    def _bound(self, context, identifier=None, plan=None):
        identifier = identifier or self._current.get(context.turn_id)
        saved = self._records.get(identifier)
        if saved is None:
            raise ConfirmationConflict('Confirmation unavailable after restart or invalidation; submit again')
        record = saved['record']
        if record.user_id!=context.user_id:
            raise PermissionError('Confirmation belongs to another user')
        if self._binding(saved['context'])!=self._binding(context) or (plan is not None and saved['plan']!=AnalysisPlan.model_validate(plan)):
            raise ConfirmationConflict('Confirmation round, plan or default context changed')
        if self._current.get(context.turn_id)!=identifier:
            raise ConfirmationConflict('Confirmation was superseded')
        if record.status not in ('expired','cancelled') and self.clock()>=record.expires_at:
            record.status='expired'
        return saved

    def read(self, context, plan=None):
        with self._lock:
            return self._bound(context,plan=plan)['record'].model_copy(deep=True)

    def decide(self, context, decision, plan=None):
        with self._lock:
            saved = self._bound(context,decision.confirmation_id,plan)
            record = saved['record']
            if decision.plan_version!=record.plan_version:
                raise ConfirmationConflict('Plan version changed')
            if record.status in ('cancelled','expired'):
                if decision.decision=='cancel' and record.status=='cancelled':return record.model_copy(deep=True)
                raise ConfirmationConflict('Confirmation cancelled or expired; submit again')
            for scope in record.requested_scopes:self.validate_scope(context.user_id,scope)
            if decision.decision=='cancel':
                if saved['claimed']:raise ConfirmationConflict('Execution already claimed; cancel through executor')
                record.status='cancelled'
            else:record.status='approved'
            return record.model_copy(deep=True)

    def claim(self, context, identifier, plan=None):
        """Atomic one-shot grant for the future executor, not a reusable bearer token."""
        with self._lock:
            saved=self._bound(context,identifier,plan)
            record=saved['record']
            if record.status!='approved' or saved['claimed']:
                raise ConfirmationConflict('Confirmation not approved or already consumed')
            for scope in record.requested_scopes:self.validate_scope(context.user_id,scope)
            grant=context.model_copy(deep=True)
            grant.approved_scopes.extend(s.model_copy(deep=True) for s in record.requested_scopes)
            grant.confirmation_ids.append(identifier)
            grant=AnalysisExecutionContext.model_validate(grant.model_dump())
            saved['claimed']=True
            return grant

    def invalidate_session(self, session_id):
        with self._lock:
            for saved in self._records.values():
                if saved['record'].session_id==session_id:saved['record'].status='expired'

    def invalidate_user(self, user_id):
        with self._lock:
            for saved in self._records.values():
                if saved['record'].user_id==user_id:saved['record'].status='expired'
