"""Server-bound, connection-local finance relations. Not a SQL authorization gate.

Only trusted server execution contexts may reach this builder. Task-04 must
reject raw sources at MCP ingress before this is used for model execution.
"""
from ..models import AnalysisExecutionContext
from ..database import ANALYSIS_RELATION_FIELDS
from ..demo_data_validation import validate_demo_data
from ..demo_data_lifecycle import TABLE_COLUMNS


EVENTS_SQL = """
WITH orders AS (
    SELECT order_id,customer_id,product_id,category,order_date FROM orders_current
    UNION ALL
    SELECT order_id,customer_id,product_id,category,order_date FROM orders_history
), events AS (
    SELECT 'payment:' || payment_id::VARCHAR AS event_id,
           payment_id::VARCHAR AS payment_id, NULL::VARCHAR AS refund_id,
           order_id, 'payment' AS event_type, paid_at::TIMESTAMPTZ AS occurred_at,
           region_snapshot::VARCHAR AS region,customer_level_snapshot::VARCHAR AS customer_level,
           amount_minor::BIGINT AS signed_amount_minor,amount_minor::BIGINT AS payment_minor,0::BIGINT AS refund_minor
    FROM payment_events WHERE status='success'
    UNION ALL
    SELECT 'refund:' || r.refund_id::VARCHAR,p.payment_id::VARCHAR,r.refund_id::VARCHAR,
           p.order_id,'refund',r.refunded_at::TIMESTAMPTZ,p.region_snapshot::VARCHAR,p.customer_level_snapshot::VARCHAR,
           -r.amount_minor::BIGINT,0::BIGINT,r.amount_minor::BIGINT
    FROM refund_events r JOIN payment_events p USING(payment_id)
    WHERE r.status='success' AND p.status='success'
)
SELECT e.event_id,e.payment_id,e.refund_id,e.order_id::VARCHAR AS order_id,
       e.event_type,e.occurred_at,e.region,e.customer_level,
       e.signed_amount_minor,e.payment_minor,e.refund_minor,
       o.customer_id::VARCHAR AS customer_id,c.customer_name::VARCHAR AS customer_name,
       o.product_id::VARCHAR AS product_id,p.product_name::VARCHAR AS product_name,
       o.category::VARCHAR AS order_category,p.category::VARCHAR AS current_product_category,
       o.order_date::DATE AS order_date
FROM events e JOIN orders o USING(order_id)
JOIN customers c USING(customer_id) JOIN products p USING(product_id)
WHERE e.region=? AND e.occurred_at>=? AND e.occurred_at<?
"""


def build_analysis_scope(connection, execution_context):
    """Return the sole allowed relation catalog for this trusted request.

    Materializing in one transaction prevents later source changes from altering
    results. Duplicate dimension keys fail before any allowed relation is made.
    Do not call twice on a connection: each call owns a fresh connection.
    """
    context = AnalysisExecutionContext.model_validate(execution_context)
    context = AnalysisExecutionContext.model_validate(context.model_dump())
    if context.approved_scopes and not context.confirmation_ids:
        raise ValueError('Additional scopes require server confirmation references')
    connection.execute('BEGIN TRANSACTION')
    try:
        tables = {}
        for table, columns in TABLE_COLUMNS.items():
            # Fixed identifiers, no model/client SQL fragments.
            fields = sorted(columns)
            cursor = connection.execute('SELECT '+','.join('"'+field+'"::VARCHAR' for field in fields)+' FROM "'+table+'"')
            tables[table] = [dict(zip(fields, row)) for row in cursor.fetchall()]
        validate_demo_data(tables)
        catalog = {}
        for index, scope in enumerate([context.subject_scope, *context.approved_scopes]):
            name = 'analysis_subject' if index == 0 else f'analysis_comparison_{index}'
            connection.execute('CREATE TEMP TABLE '+name+' AS '+EVENTS_SQL,
                               [scope.region,scope.period_start,scope.period_end_exclusive])
            description = connection.execute('SELECT * FROM '+name+' LIMIT 0').description
            catalog[name] = {
                'scope_id': scope.scope_id, 'role': scope.role,
                'scope': scope.model_dump(mode='json'),
                'columns': {column[0]: {'type': str(column[1]), 'description': ANALYSIS_RELATION_FIELDS[column[0]],
                            'unit': 'minor' if column[0] in ('signed_amount_minor','payment_minor','refund_minor') else None}
                            for column in description},
                'one_row_per_event': True, 'primary_key': ['event_id'],
                'plan_id': context.plan_id, 'plan_version': context.plan_version,
                'turn_id': context.turn_id,
            }
        connection.execute('COMMIT')
        return catalog
    except Exception:
        connection.execute('ROLLBACK')
        raise


def analysis_relation_catalog(execution_context):
    """Static trusted catalog for SQL validation before any source is read."""
    context = AnalysisExecutionContext.model_validate(execution_context)
    catalog = {}
    for index, scope in enumerate([context.subject_scope, *context.approved_scopes]):
        name = 'analysis_subject' if index == 0 else f'analysis_comparison_{index}'
        catalog[name] = dict(scope_id=scope.scope_id, role=scope.role,
                            scope=scope.model_dump(mode='json'), plan_id=context.plan_id,
                            plan_version=context.plan_version, turn_id=context.turn_id,
                            columns={name:dict(type='BIGINT' if name in ('signed_amount_minor','payment_minor','refund_minor') else 'TIMESTAMPTZ' if name=='occurred_at' else 'VARCHAR') for name in ANALYSIS_RELATION_FIELDS})
    return catalog
