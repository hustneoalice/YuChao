import test from 'node:test';
import assert from 'node:assert/strict';
import { parsePushTimes } from '../src/monitor-schedule.ts';

test('existing times retain their values, duplicates normalize', () => {
  assert.deepEqual(parsePushTimes('14:30, 9:45；14:30 10:30'), ['09:45', '10:30', '14:30']);
});
test('invalid times and over twelve slots are rejected, never silently dropped', () => {
  assert.equal(parsePushTimes('25:00'), null);
  assert.equal(parsePushTimes('09:80'), null);
  assert.equal(parsePushTimes(Array.from({ length: 13 }, (_, i) => `${i}:00`).join(',')), null);
  assert.deepEqual(parsePushTimes(''), []);
});
