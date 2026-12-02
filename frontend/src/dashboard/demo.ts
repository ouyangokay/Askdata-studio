// Local frontend fixture provider. No API requests and no production data.
export type Scenario = 'normal' | 'empty' | 'negative' | 'no-target' | 'error'
export interface Point { date: string; net: number }
export interface Level { name: string; paid: number; refund: number; net: number }
export interface Region { name: string; net: number; paid: number; refund: number; target: number | null; rate: number | null; status: string; gap: number | null; daily: Point[]; levels: Level[] }
export interface MonthData { month: string; days: number; elapsed: number; cutoff: string | null; time: number; net: number; paid: number; refund: number; target: number | null; rate: number | null; covered: number; regions: Region[]; daily: Point[] }
export function today(now = new Date()) { return new Intl.DateTimeFormat('en-CA',{timeZone:'Asia/Shanghai',year:'numeric',month:'2-digit',day:'2-digit'}).format(now) }
export function defaultMonth(now = new Date()) { const day = today(now); return day.endsWith('-01') ? new Date(Date.parse(day+'T00:00:00Z')-86400000).toISOString().slice(0,7) : day.slice(0,7) }
export function months(now = new Date()) { const first = today(now).slice(0,7)+'-01'; return Array.from({length:4},(_,i)=>{ const d=new Date(first+'T00:00:00Z');d.setUTCMonth(d.getUTCMonth()-i);return d.toISOString().slice(0,7) }) }
export function money(cents: number | null) { return cents === null ? '未配置目标' : `¥${(cents/100).toLocaleString('en-US',{maximumFractionDigits:2})}` }
export function percent(value: number | null) { return value === null ? '—' : `${value.toFixed(1)}%` }
function distribute(total: number, count: number): number[] { if(!count)return []; const weights=Array.from({length:count},(_,i)=>20+i*2+(i%4)*8);const sum=weights.reduce((a,b)=>a+b,0); const values=weights.map(w=>Math.floor(total*w/sum));values[count-1]!+=total-values.reduce((a,b)=>a+b,0);return values }
export function buildMonth(month: string, now = new Date(), scenario: Scenario = 'normal'): MonthData {
  const [year,m]=month.split('-').map(Number) as [number,number];const days=new Date(Date.UTC(year,m,0)).getUTCDate();const current=today(now);const elapsed=month<current.slice(0,7)?days:month===current.slice(0,7)?Number(current.slice(8))-1:0;const time=elapsed/days*100
  const factor=month===current.slice(0,7)?1:1+(m%3)*.12
  const totals=[680000,850000,930000].map(v=>Math.round(v*100*factor*(elapsed ? elapsed/(month===current.slice(0,7)?Math.max(1,Number(current.slice(8))-1):days):0)))
  const regions: Region[]=['华东','华南','华北'].map((name,i)=>{
    let net=scenario==='empty'?0:totals[i]!,refund=scenario==='empty'||!elapsed?0:[80000,60000,80000][i]!*100
    if(scenario==='negative'&&i===0&&elapsed){net=-1200000;refund=9000000}
    const target=scenario==='no-target'?null:100000000;const paid=net+refund;const rate=target===null?null:net/target*100;const gap=rate===null?null:rate-time
    const status=rate===null?'未配置目标':rate>=100?'已达标':elapsed===days?'未达标':gap!<=-5?'需要关注':gap!<0?'轻微落后':'进度正常'
    const daily=distribute(net,elapsed).map((v,d)=>({date:`${month}-${String(d+1).padStart(2,'0')}`,net:v}))
    const levelNet=distribute(net,3),levelRefund=distribute(refund,3)
    const levels=['普通客户','银牌客户','VIP客户'].map((name,j)=>({name,net:levelNet[j]!,refund:levelRefund[j]!,paid:levelNet[j]!+levelRefund[j]!}))
    return {name,net,paid,refund,target,rate,gap,status,daily,levels}
  }).sort((a,b)=>(a.rate===null?Infinity:a.rate)-(b.rate===null?Infinity:b.rate)||a.name.localeCompare(b.name))
  const net=regions.reduce((s,r)=>s+r.net,0),paid=regions.reduce((s,r)=>s+r.paid,0),refund=regions.reduce((s,r)=>s+r.refund,0);const covered=regions.filter(r=>r.target!==null);const target=covered.length?covered.reduce((s,r)=>s+r.target!,0):null
  return {month,days,elapsed,cutoff:elapsed?`${month}-${String(elapsed).padStart(2,'0')}`:null,time,net,paid,refund,target,rate:target===null?null:covered.reduce((s,r)=>s+r.net,0)/target*100,covered:covered.length,regions,daily:Array.from({length:elapsed},(_,i)=>({date:`${month}-${String(i+1).padStart(2,'0')}`,net:regions.reduce((s,r)=>s+r.daily[i]!.net,0)}))}
}
