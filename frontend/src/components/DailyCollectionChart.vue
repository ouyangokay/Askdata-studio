<script setup lang="ts">
import { computed,ref,onMounted,onUnmounted } from 'vue'
import type { Point } from '../dashboard/demo'
import { formatAmount } from '../dashboard/presentation'
const props=defineProps<{points:(Point & {amount?:string})[];title:string}>()
const hovered=ref<number|null>(null)
const root=ref<HTMLElement|null>(null), width=ref(736)
let observer:ResizeObserver|undefined
onMounted(()=>{observer=new ResizeObserver(entries=>{width.value=Math.max(320,entries[0]!.contentRect.width+48)});if(root.value)observer.observe(root.value)})
onUnmounted(()=>observer?.disconnect())
const bounds=computed(()=>{const vs=props.points.map(p=>p.net);return {min:Math.min(0,...vs),max:Math.max(100,...vs)}})
const plotted=computed(()=>props.points.map((p,i)=>({...p,x:50+i/Math.max(1,props.points.length-1)*(width.value-78),y:229-(p.net-bounds.value.min)/(bounds.value.max-bounds.value.min)*129})))
const ticks=computed(()=>[0,1,2,3].map(i=>bounds.value.max-(bounds.value.max-bounds.value.min)*i/3))
const empty=computed(()=>!props.points.length)
const amountLabel=(point:Point & {amount?:string})=>formatAmount(point.amount??(point.net/100).toFixed(2))
</script>
<template><article ref="root" class="collection-chart"><h2>{{ title }}</h2><p>净回款（元）</p><svg :viewBox="`0 0 ${width} 270`" role="img" :aria-label="title" @mouseleave="hovered=null"><g v-for="(v,i) in ticks" :key="i"><line x1="50" :x2="width-28" :y1="100+i*43" :y2="100+i*43" stroke="#e5ebef"/><text x="10" :y="100+i*43" fill="#72818c" font-size="10">{{ Math.round(v/100).toLocaleString() }}</text></g><polyline v-if="!empty" :points="plotted.map(p=>`${p.x},${p.y}`).join(' ')" fill="none" stroke="#087f72" stroke-width="3"/><g v-for="(p,i) in plotted" :key="p.date"><rect :x="p.x-10" y="86" width="20" height="150" fill="transparent" @mouseenter="hovered=i"/><circle v-if="hovered===i" :cx="p.x" :cy="p.y" r="4" fill="#087f72"/><title>{{ p.date }}：{{ amountLabel(p) }}</title></g><text v-for="i in [0,Math.floor((points.length-1)/3),Math.floor((points.length-1)*2/3),points.length-1].filter((v,i,a)=>v>=0&&a.indexOf(v)===i)" :key="i" :x="50+i/Math.max(1,points.length-1)*(width-78)" y="265" :text-anchor="i===points.length-1?'end':'start'" fill="#72818c" font-size="11">{{ points[i]?.date.slice(5) }}</text></svg><div v-if="hovered!==null&&points[hovered]" class="chart-tooltip">{{ points[hovered]!.date }}　{{ amountLabel(points[hovered]!) }}</div><div v-if="empty" class="chart-empty">暂无完整统计日</div><details><summary>查看每日数值</summary><p v-for="p in points" :key="p.date">{{ p.date }}　{{ amountLabel(p) }}</p></details></article></template>
<style scoped>
.collection-chart{position:relative;height:300px;background:white;border-radius:12px;min-width:0;padding:20px 24px}h2{margin:0;font-size:18px;font-weight:400;line-height:27px}p{margin:7px 0;color:#72818c;font-size:12px}svg{position:absolute;left:0;top:0;width:100%;height:270px;pointer-events:auto}h2,.collection-chart>p{position:relative;z-index:1;pointer-events:none}.chart-tooltip{position:absolute;top:62px;right:24px;background:#e3f2ef;padding:5px 10px;border-radius:6px;font-size:12px}.chart-empty{position:absolute;left:0;right:0;top:160px;text-align:center;color:#72818c;font-size:13px}details{position:absolute;bottom:5px;right:24px;font-size:10px;color:#72818c;max-height:150px;overflow:auto;background:white;z-index:2}summary{cursor:pointer}
</style>
