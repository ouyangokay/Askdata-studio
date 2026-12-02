<script setup lang="ts">
import type { QueryResult, AnalysisItemResult } from '../types'
import { displayAmount, canRetry } from '../analysis-execution.mjs'
const props=defineProps<{result:QueryResult;busy:boolean;expired:boolean}>()
const emit=defineEmits<{retry:[item:AnalysisItemResult]}>()
function scopeLabel(id:string){const c=props.result.execution_context;const s=[c?.subject_scope,...(c?.approved_scopes??[]),...(props.result.confirmation?.requested_scopes??[])].find(x=>x?.scope_id===id);return s?`${s.region} ${s.period_start.slice(0,10)} 至 ${s.period_end_exclusive.slice(0,10)}（不含结束日）`:id}
</script>
<template>
<section v-if="result.query_results?.length" class="analysis-results" aria-label="分析结果">
  <strong>{{ result.completeness === 'partial' ? '部分完成' : result.completeness === 'waiting' ? '等待确认，已有结果' : result.completeness === 'complete' ? '分析完成' : '分析未完成' }}</strong>
  <article v-for="item in result.query_results" :key="item.item_id" class="analysis-item">
    <h4>{{ item.purpose }}</h4><p>{{ item.scope_ids.map(scopeLabel).join('；') }} · {{ item.queried_at ? new Date(item.queried_at).toLocaleString() : '未成功查询' }}</p>
    <template v-if="item.status === 'succeeded'"><p v-if="!item.rows.length">查询成功，没有数据。</p><div v-else class="table-scroll"><table><thead><tr><th v-for="col in item.columns" :key="col.name">{{ col.name }}{{ col.unit === 'minor' || col.unit === 'yuan' ? '（元）' : '' }}</th></tr></thead><tbody><tr v-for="(row,i) in item.rows" :key="i"><td v-for="col in item.columns" :key="col.name">{{ displayAmount(row[col.name],col.unit) ?? '—' }}</td></tr></tbody></table></div><small v-if="item.truncated">结果已截断。</small></template>
    <template v-else><p>未完成：{{ item.diagnostic?.message || item.status }}</p><button v-if="!expired && canRetry(item,result.analysis_plan,item.item_id)" :disabled="busy" @click="emit('retry',item)">重试此项</button><small v-else-if="item.status !== 'unauthorized'">如需继续，请重新发起分析。</small></template>
  </article>
  <p v-if="result.missing_items?.length">缺失：{{ result.missing_items.map(x=>`${x.purpose}（${x.reason}）`).join('；') }}。不能将缺失项当作零或据此作完整归因。</p>
</section>
</template>
<style scoped>.analysis-results{margin:16px 0}.analysis-item{border:1px solid #dbe5e0;border-radius:10px;padding:12px;margin:10px 0}.analysis-item h4,.analysis-item p{margin:5px 0}.table-scroll{overflow:auto}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:7px;border-bottom:1px solid #eee;white-space:nowrap}</style>
