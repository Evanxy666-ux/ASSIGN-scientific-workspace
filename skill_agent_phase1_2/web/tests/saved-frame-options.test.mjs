import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { createRequire } from 'node:module';

const ts = createRequire(import.meta.url)('typescript');
const file = new URL('../lib/saved-frame-options.ts', import.meta.url);
const { outputText } = ts.transpileModule(await readFile(file, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2020 },
});
const { savedFrameOptions } = await import('data:text/javascript;base64,' + Buffer.from(outputText).toString('base64'));

function frame(id, mode, names, domain = false) {
  return {
    id, mode, anchor_id: 'ref',
    inputs: Object.fromEntries([['ref', { label: 'Reference' }], ...names.map(n => [n, { label: n }])]),
    domain_equivalence: domain ? { frame_id: id } : undefined,
  };
}

test('disambiguates two and three members while preserving option values, order and unique labels', () => {
  const pocket = frame('p', 'POCKET', ['Native']);
  const native = frame('n', 'GLOBAL', ['Native']);
  const historical = frame('h', 'GLOBAL', ['Prior', 'Control']);
  assert.deepEqual(savedFrameOptions([pocket, native, historical]), [
    { value: 'p|POCKET', label: 'Reference · POCKET' },
    { value: 'n|GLOBAL', label: 'Reference / Native · GLOBAL' },
    { value: 'h|GLOBAL', label: 'Reference / Control / Prior · GLOBAL' },
  ]);
  assert.deepEqual(savedFrameOptions([native]), [{ value: 'n|GLOBAL', label: 'Reference · GLOBAL' }]);
});

test('DOMAIN aliases keep their own value and collide only with other DOMAIN labels', () => {
  const a = frame('a', 'GLOBAL', ['One'], true);
  const b = frame('b', 'POCKET', ['Two'], true);
  assert.deepEqual(savedFrameOptions([a, b]), [
    { value: 'a|GLOBAL', label: 'Reference · GLOBAL' },
    { value: 'a|DOMAIN', label: 'Reference / One · DOMAIN' },
    { value: 'b|POCKET', label: 'Reference · POCKET' },
    { value: 'b|DOMAIN', label: 'Reference / Two · DOMAIN' },
  ]);
});

test('retains separate selectable identities for different frames with the same displayed members', () => {
  const one = frame('a', 'GLOBAL', ['Second', 'First']);
  const two = frame('b', 'GLOBAL', ['First', 'Second']);
  assert.deepEqual(savedFrameOptions([one, two]), [
    { value: 'a|GLOBAL', label: 'Reference / First / Second · GLOBAL · a' },
    { value: 'b|GLOBAL', label: 'Reference / First / Second · GLOBAL · b' },
  ]);
  assert.deepEqual(savedFrameOptions([]), []);
});
