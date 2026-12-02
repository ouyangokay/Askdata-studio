import type { AnalysisContext } from './types'
const dayMs = 86_400_000
function dateValue(value: string): number {
  const parsed = Date.parse(value + 'T00:00:00Z')
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || !Number.isFinite(parsed) || new Date(parsed).toISOString().slice(0, 10) !== value) throw new Error('请选择有效日期')
  return parsed
}
export function inclusiveEndDate(context: AnalysisContext): string {
  return new Date(dateValue(context.period_end_exclusive.slice(0, 10)) - dayMs).toISOString().slice(0, 10)
}
export function editAnalysisContext(context: AnalysisContext, region: string, start: string, end: string): AnalysisContext {
  const first = dateValue(start), last = dateValue(end)
  if (!region.trim()) throw new Error('请输入地区')
  if (first > last) throw new Error('结束日期不能早于开始日期')
  return { ...context, region: region.trim(), period_start: start + 'T00:00:00+08:00', period_end_exclusive: new Date(last + dayMs).toISOString().slice(0, 10) + 'T00:00:00+08:00' }
}
export function queryTimeLabel(value?: string | null): string {
  if (!value || !Number.isFinite(Date.parse(value))) return '查询时间未记录'
  return '查询时间：' + new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false })
}
