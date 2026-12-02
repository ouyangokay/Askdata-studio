<script setup lang="ts">defineProps<{label:string;value:string;note:string}>()</script>
<template><article class="metric-card"><p>{{ label }}</p><strong :title="value">{{ value }}</strong><small>{{ note }}</small></article></template>
<style scoped>
.metric-card{min-height:132px;padding:18px 20px;background:#fff;border-radius:12px;min-width:0}p{font-size:14px;color:#72818c;margin:0;line-height:21px}strong{display:block;margin-top:9px;font-size:28px;font-weight:400;line-height:42px;color:#172b36;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}small{display:block;margin-top:6px;font-size:12px;color:#72818c;line-height:18px}
</style>
