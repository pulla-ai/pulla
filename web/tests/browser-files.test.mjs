import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileAccess } from '../../src/pulla/browser/worker/file_access.mjs';
import { BrowserKernel } from '../../src/pulla/browser/worker/kernel.mjs';

test('browser filesystem and Playwright uploads obey the same account boundary', async () => {
  const root = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'pulla-browser-files-')));
  try {
    const workspace = path.join(root, 'session'); fs.mkdirSync(workspace);
    const outside = path.join(root, 'other.txt'); fs.writeFileSync(outside, 'private');
    fs.symlinkSync(outside, path.join(workspace, 'alias'));
    const runtime = { workspace, filePolicy: { read:[], write:[workspace] } };
    const guard = fileAccess(runtime);
    assert.throws(() => guard.fs.readFileSync(outside), /本人账号/);
    assert.throws(() => guard.fs.readFileSync(path.join(workspace, 'alias')), /本人账号/);
    class Page { async setInputFiles(selector, files) { return { selector, files }; } async screenshot(options) { return options; } }
    class Locator { async setInputFiles(files) { return files; } }
    const page = guard.wrap(new Page());
    const input = guard.wrap(new Locator());
    assert.throws(() => page.setInputFiles('input', outside), /本人账号/);
    assert.throws(() => input.setInputFiles(outside), /本人账号/);
    const shared = path.join(root, 'library'); fs.mkdirSync(shared);
    runtime.filePolicy.write.push(shared);
    runtime.filePolicy.aliases = { '/pulla/files': shared };
    guard.fs.writeFileSync('/pulla/files/shared.md', 'account');
    assert.equal(guard.fs.readFileSync(path.join(shared, 'shared.md'), 'utf8'), 'account');
    runtime.filePolicy.read.push(outside);
    assert.equal(await guard.fs.promises.readFile(outside, 'utf8'), 'private');
    assert.deepEqual(await page.setInputFiles('input', outside), { selector:'input', files:[outside] });
    assert.deepEqual(await input.setInputFiles(outside), [outside]);
    assert.throws(() => guard.fs.writeFileSync(outside, 'overwritten'), /本人账号/);
    assert.throws(() => page.screenshot({ path:outside }), /本人账号/);
    // Bundled Playwright constructors use an underscore prefix in production.
    class _Page extends Page {}
    const bundled = guard.wrap(new _Page());
    assert.throws(() => bundled.screenshot({ path: outside }), /本人账号/);
    let evaluated = false;
    runtime.evaluatePage = async () => { evaluated = true; return 'bounded'; };
    _Page.prototype.evaluate = async () => new Promise(() => {});
    assert.equal(await bundled.evaluate(() => {}), 'bounded');
    assert.equal(evaluated, true);
    runtime.filePolicy.read = [];
    assert.throws(() => guard.fs.readFileSync(outside), /本人账号/);
    assert.throws(() => guard.fs.openSync(outside, 'r'), /Bash/);
    const kernel = new BrowserKernel();
    try {
      await kernel.initialize({ ...runtime, facade: () => ({}) }, () => {});
      assert.equal(await kernel.evaluate('await require("fs/promises").writeFile(workspace + "/own.txt", "ok"); await require("fs/promises").readFile(workspace + "/own.txt", "utf8")'), 'ok');
      await assert.rejects(() => kernel.evaluate('require("child_process")'), /Bash/);
    } finally { kernel.close(); }
  } finally { fs.rmSync(root, { recursive:true, force:true }); }
});
