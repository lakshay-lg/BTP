const {test} = require('node:test');
const assert = require('node:assert/strict');
const {canScheduleHandoff} = require('../static/handoff-state.js');

test('every ready supported project type can continue to scheduling', () => {
  for (const project_type of ['STP', 'MEP', 'RWH']) {
    assert.equal(canScheduleHandoff({status: 'ready', project_type}), true);
  }
});

test('draft and unknown handoffs cannot continue to scheduling', () => {
  assert.equal(canScheduleHandoff({status: 'needs_review', project_type: 'STP'}), false);
  assert.equal(canScheduleHandoff({status: 'ready', project_type: 'BUILDING'}), false);
  assert.equal(canScheduleHandoff(null), false);
});
