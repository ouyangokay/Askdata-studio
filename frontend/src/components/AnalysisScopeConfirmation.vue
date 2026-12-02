<script setup lang="ts">
import type { QueryResult } from '../types'
defineProps<{result: QueryResult; busy: boolean; expired: boolean}>()
const emit=defineEmits<{decision:[value:'confirm'|'cancel']}>()
</script>
<template>
  <section v-if="result.confirmation && result.execution_status === 'waiting_confirmation'" class="analysis-confirm" aria-label="范围确认">
    <strong>确认本轮额外读取范围</strong>
    <p>默认主体：{{ result.requested_analysis_context?.region }} · {{ result.requested_analysis_context?.period_start.slice(0,10) }} 至 {{ result.requested_analysis_context?.period_end_exclusive.slice(0,10) }}（不含结束日）</p>
    <p v-for="scope in result.confirmation.requested_scopes" :key="scope.scope_id">拟读取：{{ scope.region }} · {{ scope.period_start.slice(0,10) }} 至 {{ scope.period_end_exclusive.slice(0,10) }}（不含结束日） · {{ scope.purpose }}</p>
    <p v-if="expired" role="status">确认已失效，请重新提交问题。</p>
    <template v-else><button :disabled="busy" @click="emit('decision','confirm')">确认并继续</button><button :disabled="busy" @click="emit('decision','cancel')">取消</button></template>
  </section>
</template>
<style scoped>.analysis-confirm{background:#eef6f3;border:1px solid #b9d8cf;border-radius:12px;padding:16px;margin:12px 0}.analysis-confirm p{margin:8px 0}.analysis-confirm button{margin-right:10px;padding:7px 14px;border:1px solid #28765e;border-radius:6px;background:white;color:#185c49}.analysis-confirm button:disabled{opacity:.5}</style>
