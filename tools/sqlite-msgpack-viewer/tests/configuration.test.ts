import assert from 'node:assert/strict';
import { test } from 'node:test';
import { normalizeRules, setColumnRule } from '../src/configuration';
import type { DecoderRule } from '../src/types';

const rule: DecoderRule = { database: 'C:/data/chat.db', table: 'checkpoints', column: 'checkpoint', decoder: 'langgraph' };

test('configured rules are copied without retaining mutable objects', () => {
  const input = [{ ...rule }];
  const actual = normalizeRules(input);
  input[0].decoder = 'none';
  assert.equal(actual[0].decoder, 'langgraph');
  assert.deepEqual(normalizeRules([]), []);
});

test('invalid configuration reports a useful error rather than enabling broad decoding', () => {
  for (const input of [null, {}, [{ ...rule, decoder: 'eval' }], [{ ...rule, database: '' }]]) {
    assert.throws(() => normalizeRules(input), /配置|规则|解码/);
  }
});

test('setting a column rule replaces its previous exact rule and takes precedence over globs', () => {
  const existing: DecoderRule[] = [{ ...rule, database: '*' }, { ...rule, decoder: 'msgpack' }];
  const updated = setColumnRule(existing, { ...rule, decoder: 'none' });
  assert.equal(updated.length, 2);
  assert.equal(updated[0].decoder, 'none');
  assert.equal(updated[1].database, '*');
  assert.equal(existing[1].decoder, 'msgpack');
});
