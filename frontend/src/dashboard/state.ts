/** One independent instance per screen. A new selection cancels and suppresses the old one. */
export class DashboardRequests {
  private generation = 0
  private controller: AbortController | null = null
  invalidate(): void { this.generation++; this.controller?.abort(); this.controller = null }
  async run<T>(load: (signal: AbortSignal) => Promise<T>): Promise<T | undefined> {
    this.invalidate()
    const generation = this.generation
    const controller = new AbortController()
    this.controller = controller
    try {
      const value = await load(controller.signal)
      return generation === this.generation ? value : undefined
    } catch (error) {
      if (generation !== this.generation || controller.signal.aborted) return undefined
      throw error
    } finally { if (generation === this.generation) this.controller = null }
  }
}
