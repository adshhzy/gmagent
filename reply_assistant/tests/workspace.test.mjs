import assert from 'node:assert/strict';
import { test } from 'node:test';
import { WorkspacePointers, textDifference } from '../web/workspace.mjs';

function storage() {
  const entries = new Map();
  return { entries, getItem: key => entries.get(key) ?? null,
    setItem: (key, value) => entries.set(key, String(value)), removeItem: key => entries.delete(key) };
}

test('workspace pointers retain opaque handles across remounts and isolate scopes', () => {
  const local = storage(), original = new WorkspacePointers('reply-test', local);
  const composer = original.composer();
  const first = JSON.stringify(['group-a', 'actor-a']), other = JSON.stringify(['group-b', 'actor-a']);
  original.remember(first, 'opaque-session-001');
  original.remember(other, 'opaque-session-002');
  const restored = new WorkspacePointers('reply-test', local);
  assert.equal(restored.composer(), composer);
  assert.equal(restored.session(first), 'opaque-session-001');
  assert.equal(restored.session(other), 'opaque-session-002');
  assert.equal(restored.session(JSON.stringify(['group-a', 'actor-b'])), null);
  assert.equal(new WorkspacePointers('practice-test', local).session(first), null);
  assert.deepEqual([...local.entries.values()], [composer, 'opaque-session-001', 'opaque-session-002']);
  assert.equal([...local.entries.values()].some(value => value.includes('原稿') || value.includes('instruction')), false);
  restored.remember(first, null);
  assert.equal(original.session(first), null);
  assert.equal(original.session(other), 'opaque-session-002');
});

test('blocked storage does not stop editing from opening', () => {
  const denied = () => { throw new Error('Storage disabled'); };
  const pointers = new WorkspacePointers('disabled', { getItem: denied, setItem: denied, removeItem: denied });
  assert.equal(pointers.session('scope'), null);
  assert.doesNotThrow(() => pointers.remember('scope', 'opaque-session'));
  assert.doesNotThrow(() => pointers.remember('scope', null));
  assert.match(pointers.composer(), /^[0-9a-f-]{36}$/);
});

test('difference preserves empty, insertion, removal and identical texts exactly', () => {
  assert.deepEqual(textDifference('', ''), { prefix: '', removed: '', added: '', suffix: '' });
  assert.deepEqual(textDifference('原稿', '原稿'), { prefix: '原稿', removed: '', added: '', suffix: '' });
  assert.deepEqual(textDifference('前后', '前新增后'), { prefix: '前', removed: '', added: '新增', suffix: '后' });
  assert.deepEqual(textDifference('前删除后', '前后'), { prefix: '前', removed: '删除', added: '', suffix: '后' });
});

test('difference never splits supplementary code points or normalizes original text', () => {
  const before = '👍 前提 e\u0301 测试通过 👩‍💻\r\n尾句', after = '👍 前提 é 测试通过 🧑‍💻\n尾句';
  const diff = textDifference(before, after);
  assert.equal(diff.prefix + diff.removed + diff.suffix, before);
  assert.equal(diff.prefix + diff.added + diff.suffix, after);
  assert.equal(diff.prefix, '👍 前提 ');
  assert.equal(diff.suffix, '\n尾句');
  const faces = textDifference('A😀B', 'A😃B');
  assert.deepEqual(faces, { prefix: 'A', removed: '😀', added: '😃', suffix: 'B' });
  const literal = '<script>draft()</script> & "原稿"';
  assert.equal(Object.values(textDifference('', literal)).join(''), literal);
});

test('many mixed Unicode inputs reconstruct both original versions without loss', () => {
  const characters = ['中', '文', '🙂', '𠀀', 'e', '\u0301', '\r', '\n', '<', '>', '&', ' '];
  let seed = 279;
  const random = limit => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed % limit; };
  const word = () => Array.from({ length: random(40) }, () => characters[random(characters.length)]).join('');
  for (let i = 0; i < 200; i++) {
    const before = word(), after = word(), diff = textDifference(before, after);
    assert.equal(diff.prefix + diff.removed + diff.suffix, before);
    assert.equal(diff.prefix + diff.added + diff.suffix, after);
  }
});
