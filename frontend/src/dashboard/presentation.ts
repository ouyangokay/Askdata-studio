/** Display formatting only. All production amounts, thresholds and statuses come from the API. */
export function formatAmount(value: string | null | undefined): string {
  if (value == null) return '—'
  const match = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(value)
  if (!match) return '—'
  return `¥${match[1]}${match[2]!.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}.${(match[3] ?? '').padEnd(2, '0')}`
}
export function formatPercent(value: number | null | undefined): string {
  return value == null ? '—' : `${value.toFixed(1)}%`
}
export function statusLabel(status: string, target?: string): string {
  if (target === 'invalid') return '目标无效'
  return ({ needs_attention: '需要关注', slightly_behind: '轻微落后', on_track: '进度正常', achieved: '已达标', not_achieved: '未达标', no_target: '未配置目标' } as Record<string, string>)[status] ?? '暂无状态'
}
