import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';
const src = readFileSync(new URL('../src/utils/chatHistory.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(src, {compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022}}).outputText;
const {mergeHistory} = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'));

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
