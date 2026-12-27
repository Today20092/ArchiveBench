import test from 'node:test';
import assert from 'node:assert/strict';
import {blindEvidence, blindSummary} from './blind.js';

test('blind evidence follows measured data across same-run updates, independently of pack and review edits', () => {
  const result = {identity:'same', samples:[{id:'scene'}], trials:[{id:'trial', vmaf:94}]};
  const original = blindEvidence(result);
  assert.equal(blindEvidence({...result, preset_pack:{quality_floor:95}, reviews:[{}]}), original);
  for (const change of [{vmaf:93}, {scoring_backend:'libvmaf_cuda'}, {sha256:'new'}, {subsample:4}]) {
    assert.notEqual(blindEvidence({...result, trials:[{...result.trials[0], ...change}]}), original);
  }
  result.trials.push({id:'refinement'});
  assert.notEqual(blindEvidence(result), original);
});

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
