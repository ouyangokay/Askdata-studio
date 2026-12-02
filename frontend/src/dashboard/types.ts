export interface AnalysisContext { version: 1; source: 'dashboard'; region: string; period_start: string; period_end_exclusive: string; timezone: 'Asia/Shanghai'; metric: 'net_cash_receipts'; metric_version: 1 }
export interface DashboardOptions { business_date: string; timezone: string; default_month: string; available_months: string[]; is_demo: boolean; data_version: string; data_status: 'ready' }
export interface DashboardMeta { month: string; period_start: string; period_end_exclusive: string; data_through: string | null; generated_at: string; timezone: string; is_demo: boolean; data_version: string }
export interface DashboardMetrics { net_amount: string; payment_amount: string; refund_amount: string; target_amount: string | null; completion_rate: number | null }
export type TargetStatus = 'configured' | 'missing' | 'invalid'
export type ProgressStatus = 'needs_attention' | 'slightly_behind' | 'on_track' | 'achieved' | 'not_achieved' | 'no_target'
export interface RegionProgress extends DashboardMetrics { region: string; progress_gap_pp: number | null; target_status: TargetStatus; progress_status: ProgressStatus }
export interface DailyPoint { date: string; payment_amount: string; refund_amount: string; net_amount: string }
export interface DashboardOverview { meta: DashboardMeta; metrics: DashboardMetrics; coverage: { targeted_regions: string[]; missing_target_regions: string[]; invalid_target_regions: string[]; targeted_net_amount: string | null; target_amount: string | null; total_region_count: number }; time_progress: number; daily: DailyPoint[]; regions: RegionProgress[]; attention_regions: RegionProgress[] }
export interface DashboardRegion { meta: DashboardMeta; region: string; metrics: DashboardMetrics; progress: { time_progress: number; progress_gap_pp: number | null; monthly_remaining_amount: string | null; over_target_amount: string | null; expected_amount: string | null; schedule_shortfall_amount: string | null; remaining_days: number; required_daily_amount: string | null; target_status: TargetStatus; progress_status: ProgressStatus }; daily: DailyPoint[]; customer_levels: { customer_level: string; payment_amount: string; refund_amount: string; net_amount: string }[]; analysis_context: AnalysisContext }

export type DashboardRegionDetail = DashboardRegion
