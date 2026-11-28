export class WorkspaceSaves<T> {
  private pending = new Map<string, Promise<void>>()
  private snapshots = new Map<string, T>()
  private errors = new Map<string, unknown>()
  private removed = new Set<string>()
  private removing = new Set<string>()
  private write: (id: string, value: T) => Promise<unknown>
  private changed: () => void
  constructor(write: (id: string, value: T) => Promise<unknown>, changed: () => void = () => {}) { this.write = write; this.changed = changed }

  save(id: string, value: T): Promise<void> {
    if (this.removed.has(id) || this.removing.has(id)) return Promise.resolve()
    this.snapshots.set(id, value)
    const previous = this.pending.get(id) ?? Promise.resolve()
    const next = previous.then(async () => {
      try {
        await this.write(id, value)
        if (this.snapshots.get(id) === value) this.errors.delete(id)
      } catch (error) {
        this.errors.set(id, error)
      }
      this.changed()
    })
    this.pending.set(id, next)
    void next.then(() => { if (this.pending.get(id) === next) this.pending.delete(id) })
    return next
  }
  failed(id: string): boolean { return this.errors.has(id) }
  retry(id: string): Promise<void> {
    const value = this.snapshots.get(id)
    return value === undefined ? Promise.resolve() : this.save(id, value)
  }
  async flush(id: string): Promise<void> { await this.pending.get(id) }
  async flushAll(): Promise<void> { await Promise.all(this.pending.values()) }
  async remove(id: string, action: () => Promise<unknown>): Promise<void> {
    if (this.removing.has(id) || this.removed.has(id)) return
    this.removing.add(id)
    try {
      await this.flush(id)
      await action()
      this.removed.add(id)
      this.errors.delete(id)
      this.snapshots.delete(id)
      this.changed()
    } finally { this.removing.delete(id) }
  }
}
