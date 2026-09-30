import test from 'node:test';
import assert from 'node:assert/strict';
import { resolveRequestedGroup, runtimeProblem, RefreshGate, FRONTEND_VERSION, PROJECTION_VERSION, installReplayFrameBridge, configureReplayEmbedding } from '../web/task-center-state.js';

test('compact replay layout applies only inside the replay iframe, never standalone maps', () => {
  for (const embedded of [false, true]) for (const replay of [false, true]) {
    const classes = new Set();
    const body = { classList: { toggle(name, enabled) { if (enabled) classes.add(name); else classes.delete(name); } } };
    const host = { location: { search: replay ? '?replayFrame=true' : '?view=map' } };
    host.parent = embedded ? {} : host;
    assert.equal(configureReplayEmbedding(host, body), embedded && replay);
    assert.equal(classes.has('replay-embedded'), embedded && replay);
  }
});

test('missing bookmarked group never silently falls back', () => {
  const groups = [{groupKey:'a'}, {groupKey:'b'}];
  assert.deepEqual(resolveRequestedGroup(groups, 'missing'), {groupKey:'',missing:'missing'});
  assert.deepEqual(resolveRequestedGroup(groups, 'b'), {groupKey:'b',missing:''});
  assert.deepEqual(resolveRequestedGroup(groups, ''), {groupKey:'a',missing:''});
});

test('replay bridge validates sender/source and serializes drawing with latest-pending-wins', async () => {
  let listener, release;
  const started = [], sent = [];
  const host = { location: { origin: 'http://local' }, parent: { postMessage: data => sent.push(data) },
    addEventListener(_name, handler) { listener = handler; } };
  installReplayFrameBridge({ host, getSourceId: () => 's', applyFrame: async frame => {
    started.push(frame.requestId);
    if (frame.requestId === '1') await new Promise(resolve => { release = resolve; });
    if (frame.requestId === '4') throw new Error('unavailable');
  } });
  const event = id => ({ origin: host.location.origin, source: host.parent,
    data: { type: 'gm-visualization-frame', sourceId: 's', groupKey: 'g', turn: 1, messageId: 'm', requestId: String(id) } });
  for (const invalid of [{ ...event(1), origin: 'http://other' }, { ...event(1), source: {} },
    { ...event(1), data: { ...event(1).data, sourceId: 'other' } },
    { ...event(1), data: { ...event(1).data, turn: -1 } }]) await listener(invalid);
  assert.deepEqual(started, []);
  const first = listener(event(1));
  await listener(event(2));
  await listener(event(3));
  assert.deepEqual(started, ['1']);
  release(); await first;
  assert.deepEqual(started, ['1', '3']);
  await listener(event(2));
  assert.deepEqual(started, ['1', '3'], 'stale request cannot replace a newer frame');
  await listener(event(4));
  assert.equal(sent.at(-1).type, 'gm-visualization-error');
  await listener(event(5));
  assert.deepEqual(started, ['1', '3', '4', '5'], 'failure must not wedge future playback');
});

test('source and projector mismatch fail closed, without repinning', () => {
  const info = {sourceId:'sqlite-abc',frontendVersion:FRONTEND_VERSION,projectionVersion:PROJECTION_VERSION,status:'ok'};
  assert.equal(runtimeProblem(info), '');
  assert.equal(runtimeProblem(info,'sqlite-abc'), '');
  assert.match(runtimeProblem(info,'sqlite-other'), /数据源已变化/);
  assert.match(runtimeProblem({...info,projectionVersion:'old'}), /版本不一致/);
  assert.match(runtimeProblem(null), /无法确认/);
});

test('switching groups/views invalidates old responses, not the new request', () => {
  const gate = new RefreshGate();
  const old = gate.begin('a:map');
  assert.equal(gate.begin('a:map'), null);
  const next = gate.begin('b:map');
  gate.finish(old);
  assert.equal(gate.current(old,'a:map'), false);
  assert.equal(gate.current(next,'b:map'), true);
  assert.equal(gate.begin('b:map'), null);
  gate.reset();
  assert.equal(gate.current(next,'b:map'), false);
  assert.ok(gate.begin('b:list'));
});
