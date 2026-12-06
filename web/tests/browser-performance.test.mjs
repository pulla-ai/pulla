import test from 'node:test';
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
