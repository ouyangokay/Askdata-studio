export function needsClarificationRestart(result: { status: string }, resumable?: boolean): boolean {
  return result.status === "waiting_clarification" && resumable === false
}
export function unavailableTableIds(selected: string[], available: string[]): string[] {
  const known = new Set(available)
  return selected.filter((id) => !known.has(id))
}
