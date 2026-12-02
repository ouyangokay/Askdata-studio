"""Conservative lineage and join-grain proof for server-scoped relations."""
import sqlglot
from sqlglot import exp
from sqlglot.optimizer.qualify import qualify
from sqlglot.optimizer.scope import Scope, traverse_scope


class AnalysisSqlRejected(ValueError):
    def __init__(self, code, message, sql):
        super().__init__(message)
        self.diagnostic=dict(stage='analysis_sql_guard',code=code,message=message,rejected_sql=sql)


def validate_analysis_sql(sql, execution_context, relation_catalog):
    from ..models import AnalysisExecutionContext
    context=AnalysisExecutionContext.model_validate(execution_context)
    def reject(message,code='unsupported_sql'):
        raise AnalysisSqlRejected(code,message,sql)
    try:
        trees=sqlglot.parse(sql,read='duckdb')
        if len(trees)!=1 or not isinstance(trees[0],exp.Query):reject('Only one read-only SELECT/WITH is supported')
        tree=trees[0]
        for cte in tree.find_all(exp.CTE):
            if cte.alias_or_name.lower() in relation_catalog:reject('CTE cannot shadow a scoped relation')
        for node in tree.walk():
            if node.key in {'insert','update','delete','create','drop','copy','command','into','lock','attach','pivot','unpivot','lateral','tablesample'}:reject('Unsupported administrative or relation structure')
            if isinstance(node,exp.Func) and node.sql_name().upper() not in {'AND','OR','NOT','SUM','AVG','MIN','MAX','COUNT','COALESCE','NULLIF','CAST','EXTRACT','TIME_TO_STR','TIMESTAMP_TRUNC','ROW_NUMBER','RANK','DENSE_RANK','DATE_TRUNC','TIMEZONE'}:
                reject('Unsupported function: '+node.sql_name())
        for scope in traverse_scope(tree):
            for source in scope.sources.values():
                if isinstance(source,exp.Table):
                    if not isinstance(source.this,exp.Identifier) or source.db or source.catalog or source.name not in relation_catalog:
                        reject('Source is outside server-scoped catalog','scope_denied')
                    meta=relation_catalog[source.name]
                    expected_scopes={s.scope_id:s.model_dump(mode='json') for s in [context.subject_scope,*context.approved_scopes]}
                    if meta.get('scope') != expected_scopes.get(meta['scope_id']):reject('Catalog scope differs from execution authorization','scope_denied')
                    if (meta['plan_id'],meta['plan_version'],meta['turn_id'])!=(context.plan_id,context.plan_version,context.turn_id):reject('Catalog belongs to another execution','scope_denied')
        schema={name:{column:info['type'] for column,info in meta['columns'].items()} for name,meta in relation_catalog.items()}
        # Bind aliases/CTEs and reject unknown or ambiguous columns before reading CSVs.
        tree=qualify(tree,dialect='duckdb',schema=schema,expand_stars=False,validate_qualify_columns=True)
        proofs={}
        money={'signed_amount_minor':'net_cash_receipts','payment_minor':'payment','refund_minor':'refund'}
        allowed_scopes={scope.scope_id for scope in [context.subject_scope,*context.approved_scopes]}
        def metadata(metric=None,unit='text'):return {'metric':metric,'unit':unit}
        analyzed_scopes=list(traverse_scope(tree))
        for scope in analyzed_scopes:
            if isinstance(scope.expression, exp.Union):
                branches=[proofs[id(branch)] for branch in scope.union_scopes]
                first=list(branches[0]['columns'].values())
                if not scope.expression.args.get('distinct') or any(c['metric'] for c in first):
                    reject('Only DISTINCT dimension unions are proven; use separate plan items for monetary unions')
                if any([(c['metric'],c['unit']) for c in branch['columns'].values()] != [(c['metric'],c['unit']) for c in first] for branch in branches[1:]):
                    reject('UNION branch units differ','metric_mismatch')
                proofs[id(scope)]={'columns':branches[0]['columns'],'keys':[],'scalar':False}
                continue
            sources={}
            for alias,source in scope.sources.items():
                if isinstance(source,Scope):sources[alias]=proofs[id(source)]
                else:
                    meta=relation_catalog[source.name]
                    if meta['scope_id'] not in allowed_scopes:reject('Unapproved scope','scope_denied')
                    sources[alias]={'columns':{k:metadata(money.get(k),'minor' if k in money else 'text') for k in meta['columns']},'keys':[{'event_id'}],'scalar':False}
            def infer(node):
                if isinstance(node,exp.Alias):return infer(node.this)
                if isinstance(node,exp.Paren):return infer(node.this)
                if isinstance(node,exp.Column):
                    if node.is_star:reject('Explicit columns required')
                    return sources[node.table]['columns'][node.name].copy()
                if isinstance(node,exp.Literal) or isinstance(node,exp.Null):return metadata(None,'count')
                if isinstance(node,(exp.Sum,exp.Avg,exp.Min,exp.Max)):
                    value=infer(node.this)
                    if isinstance(node,exp.Sum) and value['unit'] not in {'minor','yuan','count'}:reject('SUM requires a proven numeric metric','metric_mismatch')
                    return value
                if isinstance(node,exp.Count):return metadata('count','count')
                if isinstance(node,(exp.Coalesce,exp.Nullif)):
                    values=[infer(v) for v in node.iter_expressions()]
                    known=[v for v in values if v['metric']]
                    if any(v!=known[0] for v in known):reject('Conflicting metric alternatives','metric_mismatch')
                    return known[0] if known else metadata()
                if isinstance(node,(exp.Sub,exp.Add)):
                    left,right=infer(node.this),infer(node.expression)
                    if left['unit']!=right['unit']:reject('Incompatible units','metric_mismatch')
                    if isinstance(node,exp.Sub) and (left['metric'],right['metric'])==('payment','refund'):return metadata('net_cash_receipts',left['unit'])
                    if left['metric']!=right['metric']:reject('Unproven metric arithmetic','metric_mismatch')
                    return left
                if isinstance(node,exp.Div):
                    left,right=infer(node.this),infer(node.expression)
                    if left['unit']=='minor' and isinstance(node.expression,exp.Literal) and node.expression.this=='100':return metadata(left['metric'],'yuan')
                    if left['unit']==right['unit'] and left['metric'] and right['metric']:return metadata('ratio','ratio')
                    reject('Unproven division units','metric_mismatch')
                if isinstance(node,exp.AtTimeZone):
                    zone=node.args.get('zone')
                    if (not isinstance(node.this,exp.Column) or node.this.name!='occurred_at'
                            or not isinstance(zone,exp.Literal) or not zone.is_string
                            or zone.this != context.default_context.timezone):
                        reject('Timezone conversion requires occurred_at and the analysis timezone')
                    return infer(node.this)
                if isinstance(node,exp.Cast):
                    value=infer(node.this)
                    if value['metric']:reject('Metric casts require an explicit supported unit expression','metric_mismatch')
                    return value
                if isinstance(node,(exp.Window,exp.Ordered)):
                    if isinstance(node,exp.Window) and not isinstance(node.this,(exp.RowNumber,exp.Rank,exp.DenseRank)):reject('Only ranking windows supported')
                    return metadata('rank','count')
                if isinstance(node,exp.Func):
                    values=[infer(v) for v in node.iter_expressions() if not isinstance(v,exp.DataType)]
                    if any(v['metric'] for v in values):reject('Unproven metric function','metric_mismatch')
                    return metadata()
                reject('Unsupported expression: '+node.key)
            query=scope.expression
            if not isinstance(query,exp.Select):reject('Set operations require a separate verified plan item')
            # Permit only one-to-one keyed joins, or scalar aggregate comparisons.
            accumulated=set()
            base=query.args.get('from_')
            if base:accumulated.add(base.this.alias_or_name)
            for join in query.args.get('joins',[]):
                right=join.this.alias_or_name
                if join.args.get('side') not in (None,'','LEFT'):reject('Unsupported join direction')
                proof=sources[right]
                if join.args.get('kind')=='CROSS':
                    if not proof['scalar'] or not all(sources[a]['scalar'] for a in accumulated):reject('CROSS JOIN could amplify events','metric_mismatch')
                else:
                    on=join.args.get('on');pairs=[]
                    def equalities(n):
                        if isinstance(n,exp.And):return equalities(n.this)+equalities(n.expression)
                        if isinstance(n,exp.EQ) and isinstance(n.this,exp.Column) and isinstance(n.expression,exp.Column):return [(n.this,n.expression)]
                        reject('Join requires direct key equalities','metric_mismatch')
                    if on is None:reject('Join needs a proven key predicate','metric_mismatch')
                    pairs=equalities(on)
                    matched=False
                    for alias in accumulated:
                        left_keys=set();right_keys=set()
                        for x,y in pairs:
                            if x.table==right:x,y=y,x
                            if x.table==alias and y.table==right:left_keys.add(x.name);right_keys.add(y.name)
                        if any(k<=left_keys for k in sources[alias]['keys']) and any(k<=right_keys for k in proof['keys']):matched=True
                    if not matched:reject('Join cardinality is not proven one-to-one','metric_mismatch')
                accumulated.add(right)
            columns={}
            for projection in query.expressions:
                value=infer(projection)
                name=projection.alias_or_name
                if not name or name in columns:reject('Output names must be explicit and unique')
                if name.lower() in {'net_cash_receipts','net_cash_receipts_minor','净回款','净回款额'} and value['metric']!='net_cash_receipts':reject('Output label contradicts metric lineage','metric_mismatch')
                columns[name]={**value,'source_expression':projection.sql(dialect='duckdb')}
            group=query.args.get('group')
            keys=[]
            if group:
                names=[]
                for expr in group.expressions:
                    match=[p.alias_or_name for p in query.expressions if (p.this if isinstance(p,exp.Alias) else p)==expr]
                    if not match:reject('Grouping keys must be projected explicitly')
                    names.append(match[0])
                keys=[set(names)]
            elif not any(isinstance(n,exp.AggFunc) for p in query.expressions for n in p.walk()):
                for alias,source in sources.items():
                    for key in source['keys']:
                        mapping={p.name:p.alias_or_name for p in query.expressions if isinstance((p.this if isinstance(p,exp.Alias) else p),exp.Column) and (p.this if isinstance(p,exp.Alias) else p).table==alias}
                        if key<=mapping.keys():keys.append({mapping[k] for k in key})
            proofs[id(scope)]={'columns':columns,'keys':keys,'scalar':not group and any(isinstance(n,exp.AggFunc) for p in query.expressions for n in p.walk())}
        result=proofs[id(analyzed_scopes[-1])]
        return {'sql':tree.sql(dialect='duckdb'),'columns':[dict(name=name,**meta) for name,meta in result['columns'].items()]}
    except AnalysisSqlRejected:raise
    except Exception as exc:
        reject('SQL structure or column lineage cannot be proven: '+str(exc))
