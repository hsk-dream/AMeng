import assert from 'node:assert/strict';
import { test } from 'node:test';
import { DatabaseSync } from 'node:sqlite';
import { existsSync, mkdtempSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { SqliteReader } from '../src/database';
import { DatabaseWorker } from '../src/worker-client';
import type { TablePage } from '../src/types';

/** 只建立合成数据库；辅助文件的删除必须由 SQLite 完成，测试仅在 finally 清理整个临时目录。 */
function fixture() {
  const directory = mkdtempSync(join(tmpdir(), 'sqlite-msgpack-wal-'));
  const databasePath = join(directory, 'synthetic.db');
  return {
    databasePath,
    cleanup: () => rmSync(directory, { recursive: true, force: true })
  };
}

/** 最后关闭的是只读连接，留下包含已提交数据的 WAL，模拟用户打开查看器前的状态。 */
function leaveCommittedWal(databasePath: string): void {
  const writer = new DatabaseSync(databasePath);
  let observer: DatabaseSync | undefined;
  try {
    writer.exec("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; CREATE TABLE data (value TEXT); INSERT INTO data VALUES ('合成记录');");
    observer = new DatabaseSync(databasePath, { readOnly: true });
    assert.equal(observer.prepare('SELECT value FROM data').get()!.value, '合成记录');
  } finally {
    // 先关写连接、再关只读连接，避免构造阶段的最后一个写连接提前清理 WAL。
    try { writer.close(); } finally { observer?.close(); }
  }
  assert.ok(statSync(`${databasePath}-wal`).size > 32, 'fixture must retain committed WAL frames');
  assert.ok(existsSync(`${databasePath}-shm`), 'fixture must retain its WAL index');
}

function assertSidecarsRemoved(databasePath: string): void {
  assert.equal(existsSync(`${databasePath}-wal`), false, 'last writable connection should remove WAL on close');
  assert.equal(existsSync(`${databasePath}-shm`), false, 'last writable connection should remove SHM on close');
}

function assertCommittedDataPreserved(databasePath: string): void {
  const verification = new DatabaseSync(databasePath);
  try {
    assert.equal(verification.prepare('SELECT COUNT(*) AS count FROM data').get()!.count, 1);
    assert.equal(verification.prepare('SELECT value FROM data').get()!.value, '合成记录');
    // 清理日志不应更改数据库的 WAL 模式，否则下一次聊天的并发行为会发生变化。
    assert.equal(verification.prepare('PRAGMA journal_mode').get()!.journal_mode, 'wal');
  } finally { verification.close(); }
}

test('最后一个查看器连接正常关闭时清理残留 WAL，并保留已提交记录', () => {
  const run = fixture();
  try {
    leaveCommittedWal(run.databasePath);
    const reader = new SqliteReader(run.databasePath, []);
    try {
      assert.equal(reader.readPage('data').rows[0][0].text, '合成记录');
    } finally { reader.close(); }
    assertSidecarsRemoved(run.databasePath);
    assertCommittedDataPreserved(run.databasePath);
  } finally { run.cleanup(); }
});

test('其他连接仍占用时保留 WAL/SHM，原连接可继续读取和写入', () => {
  const run = fixture();
  const writer = new DatabaseSync(run.databasePath);
  try {
    writer.exec("PRAGMA journal_mode=WAL; PRAGMA wal_autocheckpoint=0; CREATE TABLE data (value TEXT); INSERT INTO data VALUES ('first');");
    const reader = new SqliteReader(run.databasePath, []);
    try { assert.equal(reader.readPage('data').rows[0][0].text, 'first'); }
    finally { reader.close(); }
    assert.ok(existsSync(`${run.databasePath}-wal`));
    assert.ok(existsSync(`${run.databasePath}-shm`));
    writer.exec("INSERT INTO data VALUES ('second');");
    assert.deepEqual(writer.prepare('SELECT value FROM data ORDER BY rowid').all().map(row => row.value), ['first', 'second']);
  } finally {
    try { writer.close(); } finally { run.cleanup(); }
  }
});

test('真实工作线程完成 dispose 后清理最后连接的 WAL/SHM', async () => {
  const run = fixture();
  let client: DatabaseWorker | undefined;
  try {
    leaveCommittedWal(run.databasePath);
    client = new DatabaseWorker(resolve('dist/worker.cjs'), run.databasePath, []);
    const page = await client.request<TablePage>('page', ['data', 0, 50]);
    assert.equal(page.rows[0][0].text, '合成记录');
    await client.dispose();
    assertSidecarsRemoved(run.databasePath);
    assertCommittedDataPreserved(run.databasePath);
  } finally {
    try { await client?.dispose(); } finally { run.cleanup(); }
  }
});
