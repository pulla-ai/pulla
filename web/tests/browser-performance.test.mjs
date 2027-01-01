import test from 'node:test';
import { EventEmitter } from 'node:events';
import { PreviewStream } from '../../src/pulla/browser/worker/preview.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { BrowserRuntime } from '../../src/pulla/browser/worker/runtime.mjs';

test('network diagnostics stay bounded and honor the selected tab', async () => {
  const runtime = new BrowserRuntime({}, {});
  for (let i = 0; i < 5000; i++) runtime.push(runtime.requests, {
    id: `req-${i}`, tab: i % 2 ? 'a' : 'b', url: 'https://cdn.example/' + 'q'.repeat(8000),
    status: i % 5 ? 200 : 503, response: { mustNeverSerialize: true },
  });
  assert.equal(runtime.requests.length, 250);
  const result = await runtime.perform('network', { tab: 'a', failed_only: true });
  assert.ok(result.requests.length > 0);
  assert.ok(result.omitted > 0);
  assert.ok(result.requests.every(r => r.tab === 'a' && r.status === 503 && !r.response));
  assert.ok(Buffer.byteLength(JSON.stringify(result)) < 13000);
  assert.deepEqual(await runtime.perform('network', { tab: 'missing' }), {
    ...result, requests: [], retained: 0, omitted: 0, failed: 0,
  });
});

test('login backup coalesces concurrent calls and never scans IndexedDB or opens pages', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'pulla-cookie-'));
  try {
    const runtime = new BrowserRuntime({}, {state_dir: dir});
    let calls = 0, release;
    runtime.context = {
      cookies: async () => { calls++; await new Promise(resolve => {release = resolve}); return [{name:'session',value:'test'}]; },
      storageState: () => { throw Error('must use persistent Chrome profile'); },
    };
    const jobs = Array.from({length:40}, () => runtime.saveStorage(true));
    assert.equal(calls, 1);
    release(); await Promise.all(jobs);
    assert.equal(calls, 1);
    await runtime.saveStorage(); assert.equal(calls, 1);
    const storage = JSON.parse(await fs.readFile(path.join(dir,'storage.json')));
    assert.equal(storage.cookies[0].name, 'session');
    assert.equal((await fs.stat(path.join(dir,'storage.json'))).mode & 0o777, 0o600);
  } finally { await fs.rm(dir, {recursive:true,force:true}); }
});

test('cookie recovery preserves databases already in the Chrome profile', async () => {
  const dir = await fs.mkdtemp(path.join(os.tmpdir(), 'pulla-cookie-restore-'));
  try {
    await fs.writeFile(path.join(dir, 'storage.json'), JSON.stringify({cookies:[{name:'login',value:'test'}],origins:[]}));
    const runtime = new BrowserRuntime({}, {state_dir:dir});
    let reset = false, cookies;
    runtime.context = {
      setStorageState: async () => { reset = true; },
      addCookies: async value => { cookies = value; },
    };
    await runtime.restoreStorage();
    assert.equal(reset, false);
    assert.equal(cookies[0].name, 'login');
  } finally { await fs.rm(dir, {recursive:true,force:true}); }
});


test('one gesture dispatches once even when the page reacts asynchronously', async () => {
  const actions = [];
  const page = { mouse: { move: async () => {} }, keyboard: {
    down: async () => {}, press: async () => actions.push("keyboard"), up: async () => {},
  } };
  const target = {};
  const rt = Object.assign(Object.create(BrowserRuntime.prototype), {
    specOf: () => null,
    pointOf: async () => ({ x: 25, y: 40 }),
    signals: async () => ({ elements: [], result: { scroll: { x: 0, y: 0 } } }),
    pointerDrag: async () => actions.push("pointer"),
    html5Drag: async () => actions.push("html5"),
    dropFilesOn: async () => { actions.push("files"); return ["example.pdf"]; },
    readScale: async () => ({ visualViewport: 1 }),
    sessionCdp: async () => ({ send: async () => actions.push("cdp") }),
  });
  for (const params of [{ mode: "dnd" }, { mode: "pointer" }, { files: ["example.pdf"] }]) {
    const result = await rt.applyDrag(page, target, params);
    assert.equal(result.dispatched, true);
    assert.equal(result.observed_change, false);
    assert.equal(result.verified, undefined);
  }
  const zoom = await rt.applyZoom(page, null, { mode: "page" });
  assert.equal(zoom.observed_change, false);
  assert.deepEqual(actions, ["html5", "pointer", "files", "keyboard"]);
});

test('preview fits the visible pane, keeps its aspect ratio and avoids repeated reflow', async () => {
  const runtime = new BrowserRuntime({}, {});
  const sizes = [];
  const page = {
    viewportSize: () => sizes.at(-1) || null,
    setViewportSize: async size => sizes.push(size),
    context: () => ({ newCDPSession: async () => ({ send: async () => ({ data: 'anBlZw==' }) }) }),
    url: () => 'about:blank', title: async () => 'preview',
  };
  runtime.context = {};
  runtime.tabs.set('tab', page);
  runtime.active = 'tab';
  page.isClosed = () => false;
  runtime.state = async () => ({ tabs: [] });
  await runtime.preview();
  await runtime.preview({ width: 0, height: 600 });
  assert.equal(sizes.length, 0);
  for (let i = 0; i < 2; i++) {
    const frame = await runtime.preview({ width: '500', height: '650' });
    assert.deepEqual(frame.viewport, { width: 960, height: 1248 });
  }
  assert.equal(sizes.length, 1);
  await runtime.preview({ width: 2400, height: 1200 });
  assert.deepEqual(sizes[1], { width: 1600, height: 800 });
});

test('live preview after a wheel captures the viewport without a stale document clip', async () => {
  const runtime = new BrowserRuntime({}, {});
  const commands = [];
  const cdp = {
    async send(method, params) {
      commands.push([method, params]);
      return { data: 'anBlZw==' };
    },
  };
  const page = {
    mouse: { wheel: async (dx, dy) => commands.push(['wheel', dx, dy]) },
    context: () => ({ newCDPSession: async () => cdp }),
    viewportSize: () => null,
    evaluate: async () => ({ width: 960, height: 726, dpr: 2 }),
    url: () => 'about:blank', title: async () => 'preview',
  };
  runtime.context = {};
  runtime.control = 'human';
  runtime.tabs.set('tab', page);
  runtime.active = 'tab';
  page.isClosed = () => false;
  runtime.saveTabs = async () => {};
  runtime.state = async () => ({ tabs: [] });
  for (const dy of [248, -248]) {
    await runtime.human({ kind: 'scroll', dy });
    const frame = await runtime.preview({ quality: 65 });
    assert.deepEqual(commands.splice(0), [
      ['wheel', 0, dy],
      ['Page.captureScreenshot', { format: 'jpeg', quality: 65, captureBeyondViewport: false }],
    ]);
    assert.equal(frame.data, 'anBlZw==');
    assert.deepEqual(frame.viewport, { width: 960, height: 726, dpr: 2 });
  }
});

test('live preview acknowledges frames, skips superseded pixels and stops without retaining listeners', async () => {
  const commands = [];
  const cdp = Object.assign(new EventEmitter(), { send: async (name, params) => commands.push([name, params]) });
  const stream = new PreviewStream();
  const read = (after = '0', width = 960) => stream.read(cdp, { width, height: 726 }, 60, after);
  const push = sessionId => cdp.emit('Page.screencastFrame', { sessionId, data: 'frame-' + sessionId });
  const first = read();
  push(1);
  const { frame_id, data } = await first;
  assert.equal(data, 'frame-1');
  assert.equal(commands[0][1].maxWidth, 960);
  push(2);
  push(3);
  const last = await read(frame_id);
  assert.equal(last.data, 'frame-3');
  assert.deepEqual(commands.slice(1).map(([name, p]) => [name, p.sessionId]),
    [1, 2, 3].map(id => ['Page.screencastFrameAck', id]));
  const heartbeat = await read(last.frame_id);
  assert.deepEqual(heartbeat, { frame_id: last.frame_id });
  const pending = read(last.frame_id);
  const resized = read(last.frame_id, 1080);
  assert.equal(await pending, null);
  push(4);
  assert.equal((await resized).data, 'frame-4');
  stream.stop();
  assert.equal(commands.at(-1)[0], 'Page.stopScreencast');
  assert.equal(cdp.listenerCount('Page.screencastFrame'), 0);
});

test('a passive viewer never creates a closed tab or sends a stale click into another tab', async () => {
  const rt = new BrowserRuntime({}, {});
  rt.context = { newPage: () => assert.fail('unexpected page creation') };
  assert.equal((await rt.preview()).started, false);
  assert.equal((await rt.state()).started, false);
  rt.control = 'human';
  const page = { isClosed: () => false, url: () => 'about:blank' };
  rt.tabs.set('first', page);
  rt.tabs.set('second', page);
  rt.active = 'second';
  await assert.rejects(rt.human({ kind: 'click', tab: 'first' }), /标签页/);
  await assert.rejects(rt.human({ kind: 'type', text: 'test', tab: 'closed' }), /标签页/);
});

test('human input targets the visible scroll region and sends only the second pair of a double click', async () => {
  const rt = new BrowserRuntime({}, {});
  rt.control = 'human';
  rt.active = 't';
  const calls = [];
  const cdp = { send: async (...args) => calls.push(args) };
  const mouse = Object.fromEntries(['move', 'down', 'up', 'click'].map(name => [name, (...args) => calls.push([name, ...args])]));
  rt.tabs.set('t', { mouse, isClosed: () => false, url: () => 'about:blank',
    context: () => ({ newCDPSession: async () => cdp }) });
  rt.saveTabs = () => assert.fail('do not write tab state on every gesture');
  await rt.human({ kind: 'scroll', x: 140, y: 78, dx: -10, dy: 88 });
  await rt.human({ kind: 'click', x: 140, y: 78 });
  await rt.human({ kind: 'click', x: 140, y: 78, click_count: 2 });
  assert.deepEqual(calls, [
    ['Input.dispatchMouseEvent', { type: 'mouseWheel', x: 140, y: 78, deltaX: -10, deltaY: 88 }],
    ['click', 140, 78, { clickCount: 1 }], ['move', 140, 78], ['down', { clickCount: 2 }], ['up', { clickCount: 2 }],
  ]);
});

test('live preview falls back to an unclipped viewport on unsupported Chrome', async () => {
  const rt = new BrowserRuntime({}, {});
  const cdp = Object.assign(new EventEmitter(), {
    async send(method, params) {
      if (method === 'Page.startScreencast') throw new Error('not supported');
      if (method === 'Page.captureScreenshot') {
        assert.equal(params.captureBeyondViewport, false);
        assert.equal(params.clip, undefined);
        return { data: 'one-shot' };
      }
    },
  });
  rt.active = 't';
  rt.tabs.set('t', { isClosed: () => false, url: () => 'about:blank',
    viewportSize: () => ({ width: 1024, height: 768 }), context: () => ({ newCDPSession: async () => cdp }) });
  const frame = await rt.preview({ after: '0' });
  assert.equal(frame.data, 'one-shot');
  assert.equal(cdp.listenerCount('Page.screencastFrame'), 0);
});

test('only the untouched launch tab can satisfy a new-tab open', async () => {
  const rt = new BrowserRuntime({}, {});
  const makePage = () => Object.assign(new EventEmitter(), {
    url: () => 'about:blank', goto: async () => {}, bringToFront: async () => {},
  });
  const blank = makePage();
  rt.context = { newPage: async () => makePage() };
  rt.saveTabs = async () => {};
  rt.attach(blank);
  rt.initialBlank = rt.active;
  assert.equal(await rt.open('https://example.test', { new_tab: true }), blank);
  assert.equal(rt.tabs.size, 1);
  rt.initialBlank = rt.active;
  await rt.page(); // A script can setContent without ever changing about:blank.
  assert.notEqual(await rt.open('https://second.test', { new_tab: true }), blank);
  assert.equal(rt.tabs.size, 2);
});

test('a later open can launch Chrome again after the previous context disconnected', async () => {
  const rt = new BrowserRuntime({}, {});
  let launches = 0;
  rt._launch = async () => { launches++; return rt.context = {}; };
  const [one, two] = await Promise.all([rt.ensure(), rt.ensure()]);
  assert.equal(one, two);
  rt.context = undefined;
  assert.notEqual(await rt.ensure(), one);
  assert.equal(launches, 2);
});
