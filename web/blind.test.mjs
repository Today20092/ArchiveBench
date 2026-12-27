import test from 'node:test';
import assert from 'node:assert/strict';
import {blindSummary} from './blind.js';

test('only a tentative estimate is presented as a usable tolerance', () => {
  const tentative = {status:'tentative', tolerance:0.004321};
  assert.match(blindSummary(tentative), /Tentative tolerance of 0\.004321 VMAF/);
  for (const status of ['insufficient', 'conflict', 'invalid']) {
    assert.doesNotMatch(blindSummary({...tentative, status}), /0\.004321/);
  }
  assert.match(blindSummary({...tentative, tolerance:NaN}), /No reliable/);
  assert.match(blindSummary({status:'conflict'}), /conflict/);
});

test('replaying a single pair never suggests doing more of the same', () => {
  const one = blindSummary({status:'insufficient', available:1, rounds:20});
  assert.match(one, /Only one pair/);
  assert.match(one, /different pair/);
});
