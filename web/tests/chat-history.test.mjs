import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const src = readFileSync(new URL('../src/utils/chatHistory.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(src, {compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022}}).outputText;
const {hasSavedReply, mergeHistory, updateSupplement, withSessionTitle} = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'));

test('history replaces the matching stream only, even for identical answers', () => {
  const messages = [{role:'assistant', body:{text:'你好', turn_id:'first'}}, {role:'user', body:{text:'你好'}}];
  assert.equal(hasSavedReply(messages, 'second'), false);
  messages.push({role:'assistant', body:{text:'你好', turn_id:'second'}});
  assert.equal(hasSavedReply(messages, 'second'), true);
  assert.equal(hasSavedReply([{role:'assistant',body:{text:'你好'}}], 'second'), false);
});

test('a late rename only updates its own title and preserves newer messages and work', () => {
  const current = {id:'b', title:'original', messages:[1,2], work:{revision:6}};
  const saved = {id:'a', title:'new title', title_locked:true, updated_at:'now', messages:[], work:null};
  assert.equal(withSessionTitle(current, saved), current);
  assert.deepEqual(withSessionTitle(current, {...saved, id:'b'}), {
    ...current, title:'new title', title_locked:true, updated_at:'now',
  });
});

test('late supplement text and HTTP replies cannot revert a terminal SDK state to queued', () => {
  for (const state of ['delivered', 'rejected', 'cancelled']) {
    const items = [];
    updateSupplement(items, {input_id:'a', text:'', state});
    updateSupplement(items, {input_id:'a', text:'外部回执', state:'queued', source:'work_relay'});
    updateSupplement(items, {input_id:'a', text:'外部回执', state:'queued'});
    assert.deepEqual(items, [{input_id:'a', text:'外部回执', state, source:'work_relay'}]);
  }
});

test('loaded pages survive refresh only with the same session and immutable overlap', () => {
  const message = seq => ({seq, created_at:`time-${seq}`});
  const previous = {id:'a', messages:[1,2,3,4,5].map(message),has_older_messages:false};
  const fresh = {id:'a', messages:[4,5,6].map(message),has_older_messages:true};
  assert.deepEqual(mergeHistory(previous, fresh), {...previous,messages:[1,2,3,4,5,6].map(message)});
  assert.equal(mergeHistory({...previous,id:'other'},fresh),fresh);
  const rewind = {...fresh,messages:[{seq:4,created_at:'replacement'}]};
  assert.equal(mergeHistory(previous,rewind),rewind);
  const gap = {...fresh,messages:[8,9,10].map(message)};
  assert.equal(mergeHistory(previous,gap),gap);
});
