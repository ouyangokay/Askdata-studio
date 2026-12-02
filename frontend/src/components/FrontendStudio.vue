<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api, ApiError } from '../api'
import { DashboardRequests } from '../dashboard/state'
import { formatAmount as money, formatPercent as percent, statusLabel } from '../dashboard/presentation'
import type { AnalysisContext, DashboardOptions, DashboardOverview, DashboardRegionDetail, DailyPoint } from '../dashboard/types'
import MetricCard from './MetricCard.vue'
import DailyCollectionChart from './DailyCollectionChart.vue'

const props = withDefaults(defineProps<{ admin: boolean; displayName: string; preview?: boolean; queryBusy?: boolean }>(), { preview: false, queryBusy: false })
const emit = defineEmits<{ logout: []; analyze: [context: AnalysisContext]; sessionExpired: [] }>()
const page = ref<'overview' | 'detail' | 'query'>(props.admin ? 'overview' : 'query')
const options = ref<DashboardOptions | null>(null)
const month = ref('')
const overview = ref<DashboardOverview | null>(null)
const detail = ref<DashboardRegionDetail | null>(null)
const selectedRegion = ref('')
const busy = ref(false)
const failure = ref('')
const requests = new DashboardRequests()
let revision = 0
const meta = computed(() => page.value === 'detail' ? detail.value?.meta : overview.value?.meta)
const title = computed(() => page.value === 'detail' ? `${detail.value?.region ?? selectedRegion.value} · 回款详情` : '经营概览')
const refreshed = computed(() => meta.value ? new Date(meta.value.generated_at).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' }) : '—')
const historical = computed(() => !!meta.value && !!options.value && meta.value.month < options.value.business_date.slice(0, 7))
const chartPoints = (rows: DailyPoint[]) => rows.map(row => ({ date: row.date, net: Number(row.net_amount) * 100, amount: row.net_amount }))
const missingCount = computed(() => (overview.value?.coverage.missing_target_regions.length ?? 0) + (overview.value?.coverage.invalid_target_regions.length ?? 0))
function handleError(error: unknown) {
  if (error instanceof Error && error.name === 'AbortError') return
  if (error instanceof ApiError && error.status === 401) { emit('sessionExpired'); return }
  failure.value = error instanceof ApiError && error.status === 403 ? '当前账号没有经营看板权限。' : error instanceof Error ? error.message : '经营数据加载失败，请重试'
}
async function loadOverview() {
  if (!month.value) return
  const selected = month.value, current = ++revision
  busy.value = true; failure.value = ''
  try {
    const value = await requests.run(signal => api.dashboardOverview(selected, { signal, timeoutMs: 15000 }))
    if (value && current === revision) overview.value = value
  } catch (error) { if (current === revision) handleError(error) }
  finally { if (current === revision) busy.value = false }
}
async function initialize() {
  if (!props.admin) return
  if (props.preview) { failure.value = '前端静态预览已由真实接口页面替代。请返回登录，使用经营看板；页面不会用示例金额替代接口结果。'; return }
  const current = ++revision
  busy.value = true; failure.value = ''
  try {
    const value = await requests.run(signal => api.dashboardOptions({ signal, timeoutMs: 15000 }))
    if (!value || current !== revision) return
    options.value = value; month.value = value.default_month
    await loadOverview()
  } catch (error) { if (current === revision) handleError(error) }
  finally { if (current === revision) busy.value = false }
}
async function openRegion(region: string) {
  if (!overview.value) return
  selectedRegion.value = region; page.value = 'detail'; detail.value = null
  const current = ++revision, selectedMonth = overview.value.meta.month
  busy.value = true; failure.value = ''
  try {
    const value = await requests.run(signal => api.dashboardRegion(region, selectedMonth, { signal, timeoutMs: 15000 }))
    if (value && current === revision) detail.value = value
  } catch (error) { if (current === revision) handleError(error) }
  finally { if (current === revision) busy.value = false }
}
function navigate(destination: 'overview' | 'query') {
  revision++; requests.invalidate(); busy.value = false; failure.value = ''; page.value = destination
  if (destination === 'overview' && !overview.value && !props.preview) void initialize()
}
function startAnalysis() {
  if (!detail.value || props.queryBusy || !detail.value.meta.data_through) return
  emit('analyze', { ...detail.value.analysis_context }); navigate('query')
}
function retry() {
  if (page.value === 'detail') void openRegion(selectedRegion.value)
  else if (options.value) void loadOverview()
  else void initialize()
}
onMounted(initialize)
onUnmounted(() => { revision++; requests.invalidate() })
</script>

<template>
  <div class="frontend-studio">
    <header class="studio-topbar">
      <div class="studio-topbar-brand"><strong>AskData Studio</strong><small>数据分析工作台</small></div>
      <nav aria-label="主导航">
        <button v-if="admin" :class="{ active: page !== 'query' }" :aria-current="page !== 'query' ? 'page' : undefined" @click="navigate('overview')">经营看板</button>
        <button :class="{ active: page === 'query' }" :aria-current="page === 'query' ? 'page' : undefined" @click="navigate('query')">问数分析</button>
      </nav>
      <div class="studio-topbar-account"><span>{{ displayName }} · {{ admin ? '销售负责人' : '销售用户' }}</span><button :disabled="queryBusy" @click="emit('logout')">退出登录</button></div>
    </header>
    <!-- Keep the real query view mounted, preserving drafts, scroll and workspace state. -->
    <div v-show="page === 'query'" class="studio-existing"><div class="existing-query-view"><slot /></div></div>
    <main v-if="page !== 'query' && admin" class="studio-main">
      <header class="studio-header">
        <div><h1>{{ title }}</h1>
          <p v-if="page === 'overview'">当前显示 {{ meta?.month ?? '—' }} · 数据截至 {{ meta?.data_through ?? '暂无完整日' }} · 最近刷新 {{ refreshed }} · {{ meta?.is_demo ? '演示数据' : '经营数据' }}</p>
          <p v-else><button @click="navigate('overview')">← 返回经营概览</button> / {{ detail?.meta.month ?? overview?.meta.month }} · 截至 {{ detail?.meta.data_through ?? '暂无完整日' }}</p>
        </div>
        <div v-if="page === 'overview' && options" class="header-actions">
          <select v-model="month" aria-label="统计月份" @change="loadOverview"><option v-for="value in options.available_months" :key="value" :value="value">{{ value.replace('-', '年') }}月</option></select>
          <button :disabled="busy" @click="loadOverview">{{ busy ? '刷新中…' : '刷新' }}</button>
        </div>
        <button v-if="page === 'detail'" class="continue-query" :disabled="busy || queryBusy || !detail?.meta.data_through" @click="startAnalysis">继续问数 →</button>
      </header>
      <div v-if="failure" class="studio-error" role="alert"><strong>{{ failure }}</strong><p v-if="overview && page === 'overview'">当前保留 {{ overview.meta.month }} 的旧数据与原刷新时间，尚未更新。</p><button :disabled="busy" @click="retry">重新加载</button></div>
      <p v-if="busy" class="studio-loading" role="status">正在加载{{ month }}经营数据…</p>
      <div v-if="page === 'overview' && overview" class="studio-content" :aria-busy="busy" :class="{ updating: busy }">
        <section class="studio-metrics" aria-label="核心指标">
          <MetricCard label="净回款额" :value="money(overview.metrics.net_amount)" note="支付减退款 · 全部地区" />
          <MetricCard label="目标完成率" :value="percent(overview.metrics.completion_rate)" :note="`目标 ${money(overview.metrics.target_amount)} · 覆盖 ${overview.coverage.targeted_regions.length}/${overview.coverage.total_region_count} 地区`" />
          <MetricCard label="支付总额" :value="money(overview.metrics.payment_amount)" note="按支付发生日期" />
          <MetricCard label="退款总额" :value="money(overview.metrics.refund_amount)" note="按退款发生日期" />
        </section>
        <p v-if="missingCount" class="dashboard-coverage">有 {{ missingCount }} 个地区缺少有效目标，整体完成率仅统计有有效目标的地区；全部地区净回款仍计入总额。</p>
        <section class="studio-middle">
          <DailyCollectionChart title="每日回款趋势" :points="chartPoints(overview.daily)" />
          <article class="attention-card"><h2>{{ historical ? '未达标地区' : '需要关注' }}</h2><p>{{ overview.attention_regions.length }} 个地区{{ historical ? '未完成月度目标' : '落后至少 5 个百分点' }}</p>
            <div v-for="row in overview.attention_regions" :key="row.region" class="attention-item"><div><strong>{{ row.region }}</strong><button @click="openRegion(row.region)">查看详情 →</button></div><p>完成 {{ percent(row.completion_rate) }} · 落后 {{ Math.abs(row.progress_gap_pp ?? 0).toFixed(1) }} 个百分点</p></div>
            <p v-if="!overview.attention_regions.length" class="attention-empty">暂无需要关注的地区</p>
          </article>
        </section>
        <section class="studio-panel"><header><h2>地区目标进度</h2><p>时间进度 {{ percent(overview.time_progress) }} · 按完成率升序</p></header>
          <div class="studio-table-wrap"><table><thead><tr><th>地区</th><th>净回款额</th><th>月度目标</th><th>完成率</th><th>进度状态</th><th>操作</th></tr></thead><tbody>
            <tr v-for="row in overview.regions" :key="row.region"><td>{{ row.region }}</td><td>{{ money(row.net_amount) }}</td><td>{{ row.target_status === 'invalid' ? '目标无效' : row.target_status === 'missing' ? '未配置目标' : money(row.target_amount) }}</td><td>{{ percent(row.completion_rate) }}</td><td>{{ statusLabel(row.progress_status, row.target_status) }}</td><td><button @click="openRegion(row.region)">查看详情 →</button></td></tr>
          </tbody></table></div><p v-if="!overview.regions.length">该统计周期暂无地区数据。</p>
        </section>
      </div>
      <div v-if="page === 'detail' && detail" class="studio-content">
        <section class="studio-metrics">
          <MetricCard label="净回款额" :value="money(detail.metrics.net_amount)" :note="`支付 ${money(detail.metrics.payment_amount)} − 退款 ${money(detail.metrics.refund_amount)}`" />
          <MetricCard label="目标完成率" :value="percent(detail.metrics.completion_rate)" :note="statusLabel(detail.progress.progress_status, detail.progress.target_status)" />
          <MetricCard :label="Number(detail.progress.over_target_amount) > 0 ? '超额完成金额' : '距月度目标还差'" :value="money(Number(detail.progress.over_target_amount) > 0 ? detail.progress.over_target_amount : detail.progress.monthly_remaining_amount)" :note="`月度目标 ${money(detail.metrics.target_amount)}`" />
          <MetricCard label="当前进度缺口" :value="money(detail.progress.schedule_shortfall_amount)" :note="detail.progress.remaining_days ? `剩余 ${detail.progress.remaining_days} 天 · 日均需 ${money(detail.progress.required_daily_amount)}` : '历史月份 · 日均需求不适用'" />
        </section>
        <section class="studio-middle wide"><DailyCollectionChart :title="`${detail.region}每日净回款`" :points="chartPoints(detail.daily)" /></section>
        <section class="studio-panel levels-panel"><h2>客户等级回款构成</h2><p>采用支付时等级快照 · 退款沿用原支付等级</p>
          <div v-for="level in detail.customer_levels" :key="level.customer_level" class="level-row"><span>{{ level.customer_level }}</span><div class="level-track"><span :class="{ negative: Number(level.net_amount) < 0 }" :style="{ width: `${Math.abs(Number(level.net_amount)) / Math.max(1, ...detail.customer_levels.map(row => Math.abs(Number(row.net_amount)))) * 50}%` }"></span></div><small>净回款 {{ money(level.net_amount) }}　支付 {{ money(level.payment_amount) }}　退款 {{ money(level.refund_amount) }}</small></div>
          <div class="studio-table-wrap"><table aria-label="客户等级回款明细"><thead><tr><th>客户等级</th><th>支付金额</th><th>退款金额</th><th>净回款额</th></tr></thead><tbody><tr v-for="level in detail.customer_levels" :key="level.customer_level"><td>{{ level.customer_level }}</td><td>{{ money(level.payment_amount) }}</td><td>{{ money(level.refund_amount) }}</td><td>{{ money(level.net_amount) }}</td></tr></tbody></table></div><p v-if="!detail.customer_levels.length">暂无客户等级回款记录。</p>
        </section>
      </div>
    </main>
  </div>
</template>
<style src="../dashboard/studio.css"></style>
<style scoped>.dashboard-coverage { margin:12px 0 -8px; font-size:12px; color:#72818c; }.studio-loading { min-height:18px; }.level-track { position:relative; }.level-track::before { content:""; position:absolute; left:50%; top:-3px; height:24px; border-left:1px solid #b8c6c9; }.level-track>span { position:absolute; left:50%; }.level-track>span.negative { background:#a96310; left:auto; right:50%; }</style>
