from __future__ import annotations

"""静态 Schema 定义。

业务数据位于 ``data/databases/<database>/*.csv``；本模块仅定义表、字段和表间关系。
"""


def _field(
    name: str,
    label: str,
    field_type: str,
    description: str,
    aliases: list[str],
    role: str,
    aggregation: str = "none",
) -> dict:
    return {
        "name": name,
        "label": label,
        "type": field_type,
        "description": description,
        "aliases": aliases,
        "role": role,
        "aggregation": aggregation,
    }


ORDER_FIELDS = [
    _field("order_id", "订单编号", "整数", "订单的唯一编号，可用于订单计数", ["订单号", "订单数", "笔数"], "identifier", "count"),
    _field("region", "销售地区", "文本", "订单归属的销售大区", ["地区", "区域", "大区"], "dimension", "group"),
    _field("category", "产品类别", "文本", "订单中产品所属的业务品类", ["品类", "类别", "产品类型"], "dimension", "group"),
    _field("order_amount", "订单金额", "数值", "优惠和退款处理前的订单原始金额", ["应收金额", "原价金额"], "metric", "sum"),
    _field("paid_amount", "实付金额", "数值", "客户实际支付金额，可用于计算实际成交金额", ["销售额", "成交额", "收入", "实收"], "metric", "sum"),
    _field("status", "订单状态", "文本", "订单当前支付或退款状态", ["支付状态", "退款状态", "取消状态"], "filter", "group"),
    _field("order_date", "下单日期", "日期", "订单创建日期，格式为 YYYY-MM-DD", ["时间", "日期", "成交日期"], "time", "group"),
    _field("customer_id", "客户编号", "整数", "关联客户信息表的客户标识", ["客户ID", "企业编号"], "foreign_key"),
    _field("product_id", "产品编号", "整数", "关联产品信息表的产品标识", ["产品ID", "商品编号"], "foreign_key"),
]


SCHEMA = [
    {
        "id": "orders_current",
        "label": "当前订单明细",
        "database": "askdata_mock",
        "domain": "销售订单",
        "description": "2026年8月当前订单交易明细，适合本月、当前和近期销售查询",
        "business_terms": ["本月订单", "当前销售", "实时成交"],
        "primary_key": ["order_id"],
        "fields": ORDER_FIELDS,
    },
    {
        "id": "orders_history",
        "label": "历史订单明细",
        "database": "askdata_mock",
        "domain": "销售订单",
        "description": "2026年6月至7月历史归档订单，适合历史趋势和跨月对比",
        "business_terms": ["历史订单", "往期销售", "归档成交"],
        "primary_key": ["order_id"],
        "fields": ORDER_FIELDS,
    },
    {
        "id": "customers",
        "label": "客户信息",
        "database": "askdata_mock",
        "domain": "客户经营",
        "description": "客户名称、客户等级和所在地区，用于客户维度分析",
        "business_terms": ["客户画像", "客户分层", "企业客户"],
        "primary_key": ["customer_id"],
        "fields": [
            _field("customer_id", "客户编号", "整数", "客户唯一标识，可与订单关联", ["客户ID", "企业编号"], "identifier"),
            _field("customer_name", "客户名称", "文本", "企业客户的展示名称", ["客户", "企业名称", "公司名称"], "dimension", "group"),
            _field("customer_level", "客户等级", "文本", "战略、重点或普通客户分层", ["客户层级", "客户级别"], "dimension", "group"),
            _field("region", "客户地区", "文本", "客户注册或主要经营所在大区", ["客户区域", "所在地区"], "dimension", "group"),
        ],
    },
    {
        "id": "products",
        "label": "产品信息",
        "database": "askdata_mock",
        "domain": "产品经营",
        "description": "产品名称和产品类别，用于产品维度分析",
        "business_terms": ["产品目录", "商品信息", "产品线"],
        "primary_key": ["product_id"],
        "fields": [
            _field("product_id", "产品编号", "整数", "产品唯一标识，可与订单关联", ["产品ID", "商品编号"], "identifier"),
            _field("product_name", "产品名称", "文本", "具体产品或服务名称", ["产品", "商品", "服务名称"], "dimension", "group"),
            _field("category", "产品类别", "文本", "产品所属业务品类", ["产品线", "品类", "产品类型"], "dimension", "group"),
        ],
    },
    {
        "id": "sales_targets",
        "label": "地区销售目标",
        "database": "askdata_mock",
        "domain": "销售计划",
        "description": "按月份和地区制定的销售目标，用于目标完成率和实际销售对比",
        "business_terms": ["业绩目标", "销售预算", "目标完成率"],
        "primary_key": ["target_id"],
        "fields": [
            _field("target_id", "目标编号", "整数", "销售目标记录的唯一编号", ["计划编号"], "identifier"),
            _field("target_month", "目标月份", "日期", "销售目标对应月份，格式为 YYYY-MM", ["月份", "考核月份"], "time", "group"),
            _field("region", "销售地区", "文本", "目标所属销售大区", ["地区", "区域", "大区"], "dimension", "group"),
            _field("target_amount", "销售目标", "数值", "该地区当月计划完成的销售金额", ["目标额", "业绩目标", "销售预算"], "metric", "sum"),
            _field("owner_name", "区域负责人", "文本", "负责该地区销售目标的人员", ["负责人", "区域经理"], "dimension", "group"),
        ],
    },
]


RELATIONS = [
    {
        "left_table": "orders_current",
        "left_field": "customer_id",
        "right_table": "customers",
        "right_field": "customer_id",
        "description": "当前订单所属客户",
    },
    {
        "left_table": "orders_history",
        "left_field": "customer_id",
        "right_table": "customers",
        "right_field": "customer_id",
        "description": "历史订单所属客户",
    },
    {
        "left_table": "orders_current",
        "left_field": "product_id",
        "right_table": "products",
        "right_field": "product_id",
        "description": "当前订单对应产品",
    },
    {
        "left_table": "orders_history",
        "left_field": "product_id",
        "right_table": "products",
        "right_field": "product_id",
        "description": "历史订单对应产品",
    },
    {
        "left_table": "orders_current",
        "left_field": "region",
        "right_table": "sales_targets",
        "right_field": "region",
        "description": "当前销售与月度目标按地区进行业务关联，月份需额外对齐",
        "relation_type": "business",
    },
    {
        "left_table": "orders_history",
        "left_field": "region",
        "right_table": "sales_targets",
        "right_field": "region",
        "description": "历史销售与月度目标按地区进行业务关联，月份需额外对齐",
        "relation_type": "business",
    },
]


# Finance amounts are integer cents; convert to yuan only for presentation.
for _table, _columns, _description in [
    ("payment_events", ["payment_id", "order_id", "paid_at", "amount_minor", "status", "region_snapshot", "customer_level_snapshot"], "支付流水；成功支付按支付时间统计，地区与客户等级采用支付快照"),
    ("refund_events", ["refund_id", "payment_id", "refunded_at", "amount_minor", "status"], "退款流水；按退款时间统计，通过 payment_id 关联原支付快照"),
    ("cashflow_events", ["event_id", "event_type", "occurred_at", "region", "customer_level", "signed_amount_minor", "payment_minor", "refund_minor"], "净回款语义视图：成功支付为正，成功退款为负；金额单位为分，除以100为元；退款使用原支付地区与等级"),
]:
    SCHEMA.append({
        "id": _table, "label": _table, "database": "askdata_mock", "domain": "经营净回款",
        "description": _description, "business_terms": ["净回款", "支付流水", "退款", "支付快照"],
        "primary_key": [_columns[0]],
        "fields": [_field(column, column, "BIGINT" if column.endswith("minor") else "TIMESTAMPTZ" if column.endswith("_at") else "VARCHAR",
                          "整数分金额（100分=1元）" if column.endswith("minor") else _description,
                          [], "metric" if column.endswith("minor") else "dimension", "sum" if column.endswith("minor") else "none") for column in _columns],
    })
RELATIONS.append({"left_table": "refund_events", "left_field": "payment_id", "right_table": "payment_events", "right_field": "payment_id", "description": "退款关联原支付，继承支付时地区及客户等级快照"})

# Request-only catalog supplement; deliberately NOT added to global SCHEMA or
# RELATIONS. Discovery of these names never grants raw-table access.
ANALYSIS_RELATION_FIELDS = {
    'event_id': '唯一流水事件；支付与退款使用不同前缀',
    'payment_id': '原支付键；退款继承原支付快照',
    'refund_id': '退款键；支付行为空',
    'order_id': '当前及历史订单唯一并集键',
    'event_type': 'payment/refund；仅成功流水',
    'occurred_at': '支付或退款实际发生时间，上海完整日半开区间',
    'region': '支付地区快照，不取客户当前地区',
    'customer_level': '支付等级快照，退款沿用原支付等级',
    'signed_amount_minor': '净回款整数分：成功支付减成功退款',
    'payment_minor': '支付整数分，退款行零',
    'refund_minor': '退款整数分，支付行零',
    'customer_id': '由原订单唯一追溯的客户键',
    'customer_name': '客户当前名称，无历史名称快照',
    'product_id': '由原订单唯一追溯的商品键',
    'product_name': '商品当前名称，无历史名称快照',
    'order_category': '原订单记载品类',
    'current_product_category': '当前商品品类，不冒充支付时快照',
    'order_date': '原下单日期，不代替支付日期',
}
