import test from 'node:test'
import assert from 'node:assert/strict'
import { HistoryRequests } from '../src/history.ts'

test('latest selection wins when responses arrive out of order', async () => {
  const history = new HistoryRequests()
  let finish
  const first = history.run(() => new Promise(resolve => { finish = resolve }))
  const second = history.run(async () => 'second')
  assert.equal(await second, 'second')
  finish('first')
  assert.equal(await first, undefined)
})
test('invalidating on logout discards pending result', async () => {
  const history = new HistoryRequests()
  let finish
  const pending = history.run(() => new Promise(resolve => { finish = resolve }))
  history.invalidate()
  finish('old user')
  assert.equal(await pending, undefined)
})
test('failed request can be retried', async () => {
  const history = new HistoryRequests()
  await assert.rejects(history.run(async () => { throw new Error('offline') }))
  assert.equal(await history.run(async () => 'restored'), 'restored')
})
