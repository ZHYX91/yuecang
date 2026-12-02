import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { test } from 'node:test';
import ts from 'typescript';

const source = await readFile(new URL('../src/textSearch.ts', import.meta.url), 'utf8');
const { outputText } = ts.transpileModule(source, {
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
});
const { findTextPage, prepareTextSearch } = await import(
  `data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`
);

const options = { query: '(?<letter>甲)', regex: true, caseSensitive: true, wholeWord: false };

test('subsequent search pages preserve exact hit coordinates without revisiting other blocks', () => {
  const texts = ['无命中', '😀甲'.repeat(35), '间隔', '甲'.repeat(45), '😀😀甲', '末尾'];
  const reads = [];
  const blocks = texts.map((text, index) => ({
    id: String(index),
    number: index + 1,
    get text() {
      reads.push(index);
      return text;
    },
  }));
  const query = prepareTextSearch(blocks, options);
  assert.equal(query(0).count, 81);
  assert.deepEqual(reads, [0, 1, 2, 3, 4, 5]);

  reads.length = 0;
  const middle = query(1);
  assert.deepEqual(reads, [3]);
  assert.equal(middle.count, 81);
  assert.equal(middle.matches.length, 40);
  assert.equal(middle.matches[0].start, 5);

  reads.length = 0;
  const last = query(2);
  assert.deepEqual(reads, [4]);
  assert.deepEqual(last, {
    count: 81,
    matches: [
      {
        block_id: '4',
        number: 5,
        start: 2,
        end: 3,
        old_text: '甲',
        captures: ['甲'],
        named: Object.assign(Object.create(null), { letter: '甲' }),
        before: '😀😀',
        after: '',
      },
    ],
  });
  assert.deepEqual(query(3), { matches: [], count: 81 });
  assert.deepEqual(query(1), findTextPage(blocks, options, 1));
});

test('the first scan rejects a zero-width match even beyond the visible page', () => {
  const query = prepareTextSearch(
    [
      { id: 'a', number: 1, text: '甲'.repeat(50) },
      { id: 'b', number: 2, text: '乙' },
    ],
    { ...options, query: '甲|(?=乙)' },
  );
  assert.throws(() => query(0), /空字符串/);
});
