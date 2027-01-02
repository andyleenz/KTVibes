import test from 'node:test';
import assert from 'node:assert/strict';

import {VOICE_CYCLE, cycleVoice, swapVoices, togglePinkAmber} from '../static/voice-edit.js';

test('cycleVoice walks Off -> Blue -> Pink -> Amber -> Together -> Off', () => {
  assert.deepEqual(VOICE_CYCLE, [null, 'v1', 'v2', 'v3', 'both']);
  assert.equal(cycleVoice(null), 'v1');
  assert.equal(cycleVoice(undefined), 'v1');
  assert.equal(cycleVoice('v1'), 'v2');
  assert.equal(cycleVoice('v2'), 'v3');
  assert.equal(cycleVoice('v3'), 'both');
  assert.equal(cycleVoice('both'), null);
});

test('swapVoices flips active singer pair while keeping both untouched', () => {
  assert.deepEqual(
    swapVoices(['v1', 'v2', 'both', null, undefined, 'v1']),
    ['v2', 'v1', 'both', null, null, 'v2'],
  );
  assert.deepEqual(
    swapVoices(['v1', 'v3', 'both', null, 'v1']),
    ['v3', 'v1', 'both', null, 'v3'],
  );
  assert.deepEqual(
    swapVoices(['v2', 'v3', 'both', null, 'v2']),
    ['v3', 'v2', 'both', null, 'v3'],
  );
});

test('togglePinkAmber switches between v2 (Pink) and v3 (Amber) while keeping both', () => {
  assert.deepEqual(
    togglePinkAmber(['v1', 'v2', null, 'both']),
    ['v1', 'v3', null, 'both'],
  );
  assert.deepEqual(
    togglePinkAmber(['v1', 'v3', null, 'both']),
    ['v1', 'v2', null, 'both'],
  );
  assert.deepEqual(
    togglePinkAmber(['v1', null]),
    ['v1', null],
  );
});
