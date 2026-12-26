import test from 'node:test';
import assert from 'node:assert/strict';

import {VOICE_CYCLE, cycleVoice, swapVoices, togglePinkGreen} from '../static/voice-edit.js';

test('cycleVoice walks Off -> Singer 1 -> Singer 2 -> Both -> Off', () => {
  assert.deepEqual(VOICE_CYCLE, [null, 'v1', 'v2', 'both']);
  assert.equal(cycleVoice(null), 'v1');
  assert.equal(cycleVoice(undefined), 'v1');
  assert.equal(cycleVoice('v1'), 'v2');
  assert.equal(cycleVoice('v2'), 'both');
  assert.equal(cycleVoice('both'), null);
});

test('swapVoices flips v1 and v2, or v1 and both on same-gender songs', () => {
  assert.deepEqual(
    swapVoices(['v1', 'v2', 'both', null, undefined, 'v1']),
    ['v2', 'v1', 'both', null, null, 'v2'],
  );
  assert.deepEqual(
    swapVoices(['v1', 'both', null, 'v1']),
    ['both', 'v1', null, 'both'],
  );
  assert.deepEqual(
    swapVoices(['v2', 'both', null, 'v2']),
    ['both', 'v2', null, 'both'],
  );
});

test('togglePinkGreen switches between v2 (Pink) and both (Green)', () => {
  assert.deepEqual(
    togglePinkGreen(['v1', 'v2', null, 'both']),
    ['v1', 'both', null, 'both'],
  );
  assert.deepEqual(
    togglePinkGreen(['v1', 'both', null]),
    ['v1', 'v2', null],
  );
  assert.deepEqual(
    togglePinkGreen(['v1', null]),
    ['v1', null],
  );
});
