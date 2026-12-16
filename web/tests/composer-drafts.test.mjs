import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import ts from 'typescript';

const src = readFileSync(new URL('../src/utils/composerDrafts.ts', import.meta.url), 'utf8');
const js = ts.transpileModule(src, {compilerOptions: {target: ts.ScriptTarget.ES2022, module: ts.ModuleKind.ES2022}}).outputText;
const {draftKey} = await import('data:text/javascript;base64,' + Buffer.from(js).toString('base64'));

test('composer scopes separate people, orders, pending cards, and unsubmitted template launches', () => {
  const order = {id:'s', work_kind:'report', work_id:'a'};
  const key = draftKey('alice', 's', order);
  assert.equal(key, draftKey('alice', 's', {...order, work: {revision: 3}}));
  assert.equal(draftKey('alice', 'different', order), '');
  assert.equal(draftKey('alice', 's', null), '');
  const opening = (id, draft_id) => draftKey('alice', 's', {...order, work_card: {type:'opening', id, draft_id}});
  assert.equal(opening('first'), opening('replaced', 'first'));
  assert.equal(new Set([
    key, draftKey('bob', 's', order), draftKey('alice', 's', {...order, work_id:'b'}),
    ...['a', 'b'].map(id => draftKey('alice', 's', {...order, work_card: {type:'opening', id}})),
    draftKey('alice', '', null, 'first'), draftKey('alice', '', null, 'second'), draftKey('alice', '', null),
  ]).size, 8);
});
