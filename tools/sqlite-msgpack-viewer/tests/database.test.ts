import assert from 'node:assert/strict';
import { test } from 'node:test';
import { mkdtempSync, rmSync, existsSync, readFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { DatabaseSync } from 'node:sqlite';
import { encode } from '@msgpack/msgpack';
import { SqliteReader } from '../src/database';
import type { DecoderRule } from '../src/types';

// 测试仅建立临时合成数据库，清理前先关闭全部连接，避免影响真实 checkpoint。
function fixture(run: (path: string, writer: DatabaseSync) => void) {
  const directory = mkdtempSync(join(tmpdir(), 'sqlite-viewer-'));
  const path = join(directory, 'synthetic.db');
  const writer = new DatabaseSync(path);
  try { run(path, writer); } finally { writer.close(); rmSync(directory, { recursive: true, force: true }); }
}
const rule = (decoder: DecoderRule['decoder'], table = 'data', column = 'value'): DecoderRule[] =>
  [{ database: 'synthetic.db', table, column, decoder }];

test('普通表保留大整数并拒绝未登记标识符和视图', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (id INTEGER PRIMARY KEY, value TEXT); INSERT INTO data VALUES (9223372036854775807, \'你好\'); CREATE VIEW hidden AS SELECT * FROM data;');
  const reader = new SqliteReader(path, []);
  try {
    assert.deepEqual(reader.listTables(), [{ name: 'data' }]);
    const page = reader.readPage('data');
    assert.equal(page.rows[0][0].text, '9223372036854775807');
    assert.equal(reader.inspectCell(page.pageId, 0, 'value').rawText, '你好');
    assert.throws(() => reader.readPage('data; DROP TABLE data'), /table|表/i);
    assert.throws(() => reader.readPage('hidden'), /table|表/i);
    assert.throws(() => reader.inspectCell(page.pageId, 0, 'value" FROM data'), /page|页|column|列/i);
  } finally { reader.close(); }
}));

test('WITHOUT ROWID 复合主键及 Unicode 引号标识符可以精确回读', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE "表""名" ("键""一" TEXT, "键二" INTEGER, "值" BLOB, PRIMARY KEY("键""一", "键二")) WITHOUT ROWID;');
  writer.prepare('INSERT INTO "表""名" VALUES (?, ?, ?)').run('同一键', 1, encode({ hello: 'world' }));
  writer.prepare('INSERT INTO "表""名" VALUES (?, ?, ?)').run('同一键', 2, encode({ hello: 'second' }));
  const reader = new SqliteReader(path, rule('msgpack', '表"名', '值'));
  try {
    const page = reader.readPage('表"名', 1, 1);
    assert.equal(page.hasNext, false);
    assert.deepEqual(JSON.parse(reader.inspectCell(page.pageId, 0, '值').json!), { hello: 'second' });
  } finally { reader.close(); }
}));

test('无主键表详情由 rowid 定位而非 OFFSET，已删除行明确拒绝', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value TEXT); INSERT INTO data VALUES (\'first\'), (\'second\');');
  const reader = new SqliteReader(path, []);
  try {
    const page = reader.readPage('data');
    writer.exec('DELETE FROM data WHERE rowid = 1');
    assert.equal(reader.inspectCell(page.pageId, 1, 'value').rawText, 'second');
    assert.throws(() => reader.inspectCell(page.pageId, 0, 'value'), /deleted|refresh|删除|刷新/i);
  } finally { reader.close(); }
}));

test('WAL 模式在原连接未关闭时可读取最新已提交记录', () => fixture((path, writer) => {
  writer.exec('PRAGMA journal_mode=WAL; CREATE TABLE data (value TEXT); INSERT INTO data VALUES (\'before\');');
  const reader = new SqliteReader(path, []);
  try {
    assert.equal(reader.readPage('data').rows.length, 1);
    writer.exec('INSERT INTO data VALUES (\'committed\');');
    assert.equal(reader.readPage('data').rows[1][0].text, 'committed');
  } finally { reader.close(); }
}));

test('普通回滚日志模式读取不改变文件内容且不创建缺失数据库', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value TEXT); INSERT INTO data VALUES (\'unchanged\');');
  const before = readFileSync(path);
  const reader = new SqliteReader(path, []);
  reader.readPage('data'); reader.close(); reader.close();
  assert.deepEqual(readFileSync(path), before);
  const missing = join(path, '..', 'missing.db');
  assert.throws(() => new SqliteReader(missing, []));
  assert.equal(existsSync(missing), false);
}));

test('auto 使用同行原始 type，规则只影响目标数据库且更新后旧页失效', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (type TEXT, value BLOB);');
  writer.prepare('INSERT INTO data VALUES (?, ?)').run('msgpack', encode({ answer: 42 }));
  const reader = new SqliteReader(path, rule('auto'));
  try {
    let page = reader.readPage('data');
    assert.equal(page.rows[0][1].decoded, true);
    assert.deepEqual(JSON.parse(reader.inspectCell(page.pageId, 0, 'value').json!), { answer: 42 });
    const previous = page.pageId;
    reader.setRules([{ database: 'other.db', table: 'data', column: 'value', decoder: 'msgpack' }]);
    assert.throws(() => reader.inspectCell(previous, 0, 'value'), /page|页/i);
    page = reader.readPage('data');
    const details = reader.inspectCell(page.pageId, 0, 'value');
    assert.equal(details.decoder, null); assert.equal(details.json, null); assert.ok(details.hex);
  } finally { reader.close(); }
}));

test('列配置对未匹配和显式 none 返回 none，并保留各个显式解码器', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (plain TEXT, raw BLOB, packed BLOB, graph BLOB, metadata TEXT);');
  writer.prepare('INSERT INTO data VALUES (?, ?, ?, ?, ?)').run('原文', encode('raw'), encode({ packed: true }), encode({ graph: true }), '{"ok":true}');
  const reader = new SqliteReader(path, [
    ...rule('none', 'data', 'raw'), ...rule('msgpack', 'data', 'raw'),
    ...rule('msgpack', 'data', 'packed'), ...rule('langgraph', 'data', 'graph'), ...rule('json', 'data', 'metadata'),
  ]);
  try {
    const page = reader.readPage('data');
    assert.deepEqual(page.columns, [
      { name: 'plain', type: 'TEXT', decoder: 'none' }, { name: 'raw', type: 'BLOB', decoder: 'none' },
      { name: 'packed', type: 'BLOB', decoder: 'msgpack' }, { name: 'graph', type: 'BLOB', decoder: 'langgraph' },
      { name: 'metadata', type: 'TEXT', decoder: 'json' },
    ]);
    assert.equal(page.rows[0][1].decoded, false);
    assert.equal(reader.inspectCell(page.pageId, 0, 'raw').decoder, null);
  } finally { reader.close(); }
}));

test('auto 列配置在混合格式行和分页之间保持 auto，详情继续返回每行实际解码器', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (type TEXT, value BLOB);');
  writer.prepare('INSERT INTO data VALUES (?, ?)').run('msgpack', encode({ answer: 42 }));
  writer.prepare('INSERT INTO data VALUES (?, ?)').run('json', '{"answer":43}');
  writer.prepare('INSERT INTO data VALUES (?, ?)').run('pickle', 'opaque');
  const reader = new SqliteReader(path, rule('auto'));
  try {
    const page = reader.readPage('data');
    assert.deepEqual(page.columns[1], { name: 'value', type: 'BLOB', decoder: 'auto', typeColumn: 'type' });
    assert.deepEqual([0, 1, 2].map(index => reader.inspectCell(page.pageId, index, 'value').decoder), ['langgraph', 'json', null]);
    assert.deepEqual(page.rows.map(row => row[1].decoded), [true, true, false]);
    // 当前页只有 JSON 行时，列头仍使用 auto 配置，不反推成 JSON。
    assert.deepEqual(reader.readPage('data', 1, 1).columns[1], { name: 'value', type: 'BLOB', decoder: 'auto', typeColumn: 'type' });
  } finally { reader.close(); }
}));

test('空表仍提供列解码配置及 auto 自定义类型列', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (format TEXT, value BLOB, metadata TEXT);');
  const reader = new SqliteReader(path, [{ ...rule('auto')[0], typeColumn: 'format' }, ...rule('json', 'data', 'metadata')]);
  try {
    const page = reader.readPage('data');
    assert.deepEqual(page.rows, []);
    assert.deepEqual(page.columns, [
      { name: 'format', type: 'TEXT', decoder: 'none' },
      { name: 'value', type: 'BLOB', decoder: 'auto', typeColumn: 'format' },
      { name: 'metadata', type: 'TEXT', decoder: 'json' },
    ]);
  } finally { reader.close(); }
}));

test('更新规则后重新分页返回最新列配置，移除配置恢复 none', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value BLOB);');
  const reader = new SqliteReader(path, rule('msgpack'));
  try {
    assert.equal(reader.readPage('data').columns[0].decoder, 'msgpack');
    reader.setRules(rule('json'));
    assert.equal(reader.readPage('data').columns[0].decoder, 'json');
    reader.setRules([{ ...rule('auto')[0], typeColumn: 'format' }]);
    assert.deepEqual(reader.readPage('data').columns[0], { name: 'value', type: 'BLOB', decoder: 'auto', typeColumn: 'format' });
    reader.setRules([]);
    assert.deepEqual(reader.readPage('data').columns[0], { name: 'value', type: 'BLOB', decoder: 'none' });
  } finally { reader.close(); }
}));

test('截断预览不可解码，但详情会完整回读并限制原始预览', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value BLOB);');
  writer.prepare('INSERT INTO data VALUES (?)').run(encode({ body: 'x'.repeat(100_000) }));
  const reader = new SqliteReader(path, rule('msgpack'));
  try {
    const page = reader.readPage('data');
    assert.equal(page.rows[0][0].decoded, false);
    assert.ok(page.rows[0][0].text.length < 10_000);
    const details = reader.inspectCell(page.pageId, 0, 'value');
    assert.equal(JSON.parse(details.json!).body.length, 100_000);
    assert.equal(details.rawTruncated, true); assert.ok(details.hex.length <= 4096 * 2);
  } finally { reader.close(); }
}));

test('超出 16 MiB 的值拒绝完整解码，损坏字节保留错误及 raw fallback', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value BLOB); INSERT INTO data VALUES (zeroblob(16777217)), (x\'c1\');');
  const reader = new SqliteReader(path, rule('msgpack'));
  try {
    const page = reader.readPage('data');
    const huge = reader.inspectCell(page.pageId, 0, 'value');
    assert.match(huge.error!, /16|large|大/i); assert.equal(huge.json, null); assert.equal(huge.rawTruncated, true);
    const broken = reader.inspectCell(page.pageId, 1, 'value');
    assert.ok(broken.error); assert.equal(broken.json, null); assert.equal(broken.hex, 'c1');
  } finally { reader.close(); }
}));

test('分页有上限且换页、非法行索引和关闭后均拒绝旧身份', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value INTEGER); WITH RECURSIVE n(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM n WHERE x<120) INSERT INTO data SELECT x FROM n;');
  const reader = new SqliteReader(path, []);
  try {
    const first = reader.readPage('data', 0, 1000);
    assert.ok(first.rows.length <= 100); assert.equal(first.hasNext, true);
    const second = reader.readPage('data', 100, 50);
    assert.equal(second.rows.length, 20); assert.equal(second.hasNext, false);
    assert.throws(() => reader.inspectCell(first.pageId, 0, 'value'), /page|页/i);
    assert.throws(() => reader.inspectCell(second.pageId, -1, 'value'), /row|行/i);
    assert.throws(() => reader.readPage('data', -1), /offset|偏移/i);
    reader.close(); assert.throws(() => reader.readPage('data'), /closed|关闭/i);
  } finally { reader.close(); }
}));

test('数字单元格即使命中解码规则仍保留原始类型显示', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value INTEGER); INSERT INTO data VALUES (42);');
  const reader = new SqliteReader(path, rule('msgpack'));
  try {
    const page = reader.readPage('data');
    const details = reader.inspectCell(page.pageId, 0, 'value');
    assert.equal(details.rawText, '42'); assert.equal(details.decoder, null); assert.equal(details.json, null);
  } finally { reader.close(); }
}));

test('JSON 输出超过上限明确报错并保留原始预览，不能伪装完整结果', () => fixture((path, writer) => {
  writer.exec('CREATE TABLE data (value BLOB);');
  writer.prepare('INSERT INTO data VALUES (?)').run(encode({ body: 'x'.repeat(5 * 1024 * 1024) }));
  const reader = new SqliteReader(path, rule('msgpack'));
  try {
    const page = reader.readPage('data');
    const details = reader.inspectCell(page.pageId, 0, 'value');
    assert.equal(details.json, null); assert.match(details.error!, /4 MiB/); assert.equal(details.hex.length, 8192);
  } finally { reader.close(); }
}));

test('宽表拒绝无界投影；rowid 别名被遮蔽时仍选择真实内部定位列', () => fixture((path, writer) => {
  writer.exec(`CREATE TABLE wide (${Array.from({ length: 129 }, (_, i) => `c${i} TEXT`).join(',')}); CREATE TABLE data (rowid TEXT, value TEXT); INSERT INTO data VALUES ('fake', 'actual');`);
  const reader = new SqliteReader(path, []);
  try {
    assert.throws(() => reader.readPage('wide'), /列|column/i);
    const page = reader.readPage('data');
    assert.equal(reader.inspectCell(page.pageId, 0, 'value').rawText, 'actual');
  } finally { reader.close(); }
}));

for (const encoding of ['UTF-16le', 'UTF-16be'] as const) {
  test(`${encoding} 文本、JSON 与 auto type 正确转换且 BLOB 原字节不变`, () => fixture((path, writer) => {
    // encoding 必须在创建首张表前设置；每个用例仍使用独立的合成临时库。
    writer.exec(`PRAGMA encoding='${encoding}'; CREATE TABLE data (plain TEXT, type TEXT, value TEXT, packed BLOB);`);
    const packed = encode({ binary: '原字节' });
    const source = '{"问":"好🙂"}';
    writer.prepare('INSERT INTO data VALUES (?, ?, ?, ?)').run('中文🙂', 'json', source, packed);
    const reader = new SqliteReader(path, [...rule('auto'), ...rule('msgpack', 'data', 'packed')]);
    try {
      const page = reader.readPage('data');
      assert.equal(page.rows[0][0].text, '中文🙂');
      assert.equal(page.rows[0][1].text, 'json');
      assert.equal(page.rows[0][2].decoded, true);
      assert.equal(page.rows[0][3].decoded, true);
      const details = reader.inspectCell(page.pageId, 0, 'value');
      assert.deepEqual(JSON.parse(details.json!), { 问: '好🙂' });
      assert.equal(details.rawText, source);
      const original = Buffer.from(source, 'utf16le');
      if (encoding === 'UTF-16be') original.swap16();
      assert.equal(details.byteLength, original.length);
      assert.equal(details.hex, original.toString('hex'));
      const blob = reader.inspectCell(page.pageId, 0, 'packed');
      assert.deepEqual(JSON.parse(blob.json!), { binary: '原字节' });
      assert.equal(blob.hex, Buffer.from(packed).toString('hex'));
    } finally { reader.close(); }
  }));

  test(`${encoding} 截断 TEXT 不当完整 JSON 解码，详情按库编码完整读取`, () => fixture((path, writer) => {
    writer.exec(`PRAGMA encoding='${encoding}'; CREATE TABLE data (value TEXT);`);
    const body = '中文🙂'.repeat(20_000);
    const source = JSON.stringify({ body });
    writer.prepare('INSERT INTO data VALUES (?)').run(source);
    const reader = new SqliteReader(path, rule('json'));
    try {
      const page = reader.readPage('data');
      assert.equal(page.rows[0][0].decoded, false);
      assert.equal(page.rows[0][0].error, undefined);
      assert.ok(page.rows[0][0].text.startsWith('{"body":"中文🙂'));
      const details = reader.inspectCell(page.pageId, 0, 'value');
      assert.equal(JSON.parse(details.json!).body, body);
      assert.equal(details.byteLength, Buffer.byteLength(source, 'utf16le'));
      assert.equal(details.rawTruncated, true);
      assert.ok(details.rawText.startsWith('{"body":"中文🙂'));
      assert.equal(details.hex.length, 8192);
    } finally { reader.close(); }
  }));
}
