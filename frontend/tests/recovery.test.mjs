import test from 'node:test'
import assert from 'node:assert/strict'
import { unavailableTableIds, needsClarificationRestart } from '../src/recovery.ts'
test('only restored non-resumable clarifications require a restart', () => {
  assert.equal(needsClarificationRestart({ status: 'waiting_clarification' }, false), true)
  assert.equal(needsClarificationRestart({ status: 'waiting_clarification' }, true), false)
  assert.equal(needsClarificationRestart({ status: 'completed' }, false), false)
})
test('missing result references are identified without removing valid ones', () => {
  assert.deepEqual(unavailableTableIds(['a', 'b', 'c'], ['a', 'c']), ['b'])
  assert.deepEqual(unavailableTableIds(['a'], ['a']), [])
})
