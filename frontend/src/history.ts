export class HistoryRequests {
  private generation = 0

  invalidate(): void { this.generation++ }

  async run<T>(request: () => Promise<T>): Promise<T | undefined> {
    const current = ++this.generation
    try {
      const result = await request()
      return current === this.generation ? result : undefined
    } catch (error) {
      if (current !== this.generation) return undefined
      throw error
    }
  }
}
