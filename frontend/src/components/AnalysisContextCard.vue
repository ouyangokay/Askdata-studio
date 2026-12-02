<script setup lang="ts">
import { ref, watch } from 'vue'
import type { AnalysisContext } from '../dashboard/types'
import { editAnalysisContext, inclusiveEndDate } from '../dashboard/context'
const props = defineProps<{ context: AnalysisContext; disabled?: boolean }>()
const emit = defineEmits<{ change: [context: AnalysisContext] }>()
const region = ref(''), start = ref(''), end = ref(''), error = ref('')
watch(() => props.context, context => { region.value = context.region; start.value = context.period_start.slice(0, 10); end.value = inclusiveEndDate(context); error.value = '' }, { immediate: true })
function apply() {
  try { emit('change', editAnalysisContext(props.context, region.value, start.value, end.value)); error.value = '' }
  catch (caught) { error.value = caught instanceof Error ? caught.message : '条件无效' }
}
</script>
<template>
  <section class="analysis-context-card" aria-label="本次分析条件">
    <strong>本次分析条件</strong>
    <p>净回款 = 成功支付 − 成功退款 · Asia/Shanghai · 查询时读取最新数据</p>
    <form @submit.prevent="apply">
      <label>地区<input v-model="region" :disabled="disabled" required maxlength="64" /></label>
      <label>开始日期<input v-model="start" type="date" :disabled="disabled" required /></label>
      <label>结束日期（包含）<input v-model="end" type="date" :disabled="disabled" required /></label>
      <button type="submit" :disabled="disabled">应用条件</button>
    </form>
    <p>地区与日期将由服务端重新校验；修改后点击“应用条件”，仅影响后续查询。</p>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
</template>
<style scoped>
.analysis-context-card{padding:16px;margin:12px 24px;border:1px solid #dbe2eb;border-radius:12px;background:#f8fafc;font-size:13px}.analysis-context-card p{margin:8px 0;color:#5c6678}.analysis-context-card form{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}.analysis-context-card label{display:grid;gap:5px;flex:1;min-width:140px}.analysis-context-card input{width:100%;box-sizing:border-box;padding:8px;border:1px solid #ccd5e1;border-radius:6px;background:white}.analysis-context-card button{padding:9px 14px;border:0;border-radius:6px;background:#465be8;color:white}.analysis-context-card button:disabled{opacity:.5}
</style>
