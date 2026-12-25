import test from 'node:test';
import assert from 'node:assert/strict';
import { BrowserRuntime } from '../../src/pulla/browser/worker/runtime.mjs';

const submit = { kind: 'click', role: 'button', name: '提交' };

function browser(...names) {
  const clicks = [];
  const frames = names.map((label, i) => ({
    name: () => String(i), url: () => 'about:blank',
    getByRole(_role, { name, exact }) {
      return {
        count: async () => Number(exact ? label === name : label.includes(name)),
        click: async () => clicks.push(i),
      };
    },
  }));
  const runtime = new BrowserRuntime({}, {});
  runtime.context = {};
  runtime.active = 't';
  runtime.tabs.set('t', { frames: () => frames, url: () => 'about:blank', mainFrame: () => frames[0] });
  return { runtime, clicks };
}

test('browser targets exact names across frames and rejects ambiguous clicks', async () => {
  const { runtime, clicks } = browser('取消提交', '提交');
  assert.equal((await runtime.act(submit)).frame, 1);
  await assert.rejects(runtime.act({ ...submit, exact: false }), /Ambiguous/);
  assert.deepEqual(clicks, [1]);
  const duplicate = browser('提交', '提交');
  await assert.rejects(duplicate.runtime.act(submit), /Ambiguous/);
  assert.deepEqual(duplicate.clicks, []);
  await duplicate.runtime.act({ ...submit, frame: 1 });
  assert.deepEqual(duplicate.clicks, [1]);
});

test('a dispatched click remains visible if waiting fails and the rest of the batch stops', async () => {
  const { runtime, clicks } = browser('提交');
  runtime.waitFor = async () => { throw new Error('wait timed out'); };
  const result = await runtime.act({ actions: [{ ...submit, wait_for: '.thanks' }, submit] });
  assert.equal(result.steps[0].dispatched, true);
  assert.equal(result.wait_completed, false);
  assert.equal(result.wait_error, 'wait timed out');
  assert.equal(result.remaining, 1);
  assert.deepEqual(clicks, [0]);
});
