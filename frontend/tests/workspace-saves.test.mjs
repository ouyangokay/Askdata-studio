import test from 'node:test'
import assert from 'node:assert/strict'
import { WorkspaceSaves } from '../src/workspace-saves.ts'

const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r }); return { promise, resolve } }
test('serializes updates to the same conversation', async () => {
  const first = deferred(), calls = []
  const queue = new WorkspaceSaves(async (id, value) => { calls.push([id, value]); if (value === 1) await first.promise })
  const a = queue.save('a', 1), b = queue.save('a', 2)
  await Promise.resolve(); assert.deepEqual(calls, [['a', 1]])
  first.resolve(); await Promise.all([a, b]); assert.deepEqual(calls, [['a', 1], ['a', 2]])
})
test('different conversations save independently', async () => {
  const first = deferred(), calls = []
  const queue = new WorkspaceSaves(async (id) => { calls.push(id); if (id === 'a') await first.promise })
  const a = queue.save('a', 1); await queue.save('b', 2)
  assert.deepEqual(calls, ['a', 'b']); first.resolve(); await a
})
test('failed save remains retryable with latest snapshot', async () => {
  let fail = true; const calls = []
  const queue = new WorkspaceSaves(async (_, value) => { calls.push(value); if (fail) throw Error('offline') })
  await queue.save('a', 1); assert.equal(queue.failed('a'), true)
  fail = false; await queue.retry('a'); assert.equal(queue.failed('a'), false); assert.deepEqual(calls, [1, 1])
})
test('delete waits for pending save and prevents queued writes afterward', async () => {
  const first = deferred(), calls = []
  const queue = new WorkspaceSaves(async (_, value) => { calls.push(value); await first.promise })
  const saving = queue.save('a', 1); const deleting = queue.remove('a', async () => { calls.push('delete') })
  await Promise.resolve(); assert.deepEqual(calls, [1]); first.resolve(); await Promise.all([saving, deleting])
  await queue.save('a', 2); assert.deepEqual(calls, [1, 'delete'])
})
test('failed delete permits subsequent saves', async () => {
  const calls = []; const queue = new WorkspaceSaves(async (_, value) => calls.push(value))
  await assert.rejects(queue.remove('a', async () => { throw Error('failed') }))
  await queue.save('a', 2); assert.deepEqual(calls, [2])
})
