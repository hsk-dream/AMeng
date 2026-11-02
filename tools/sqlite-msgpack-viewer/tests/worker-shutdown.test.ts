import assert from 'node:assert/strict';
import { test } from 'node:test';
import { once } from 'node:events';
import { Worker } from 'node:worker_threads';
import { DatabaseSync } from 'node:sqlite';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import path from 'node:path';
import os from 'node:os';
import { DatabaseWorker } from '../src/worker-client';

/** 使用真实线程和独立临时目录；标记只记录关闭步骤，不包含数据库或聊天内容。 */
function fixture(closeBody: string) {
  const directory = mkdtempSync(path.join(os.tmpdir(), 'sqlite-msgpack-close-'));
  const script = path.join(directory, 'worker.cjs');
  const marker = path.join(directory, 'events.txt');
  writeFileSync(marker, '');
  writeFileSync(script, `
    const { parentPort, workerData } = require('node:worker_threads');
    const { appendFileSync } = require('node:fs');
    const mark = value => appendFileSync(workerData.databasePath, value + '\\n');
    const reply = (id, data) => parentPort.postMessage({ id, ok: true, data });
    let holding = false;
    parentPort.on('message', message => {
      if (message.method === 'ready') reply(message.id, { holding });
      else if (message.method === 'hold') holding = true;
      else if (message.method === 'crash') throw new Error('synthetic worker failure');
      else if (message.method === 'close') { ${closeBody} }
    });
  `);
  const client = new DatabaseWorker(script, marker, []);
  return {
    client,
    events: () => readFileSync(marker, 'utf8').trim().split('\n').filter(Boolean),
    async cleanup() {
      await client.dispose();
      // 仅删除本测试创建的目录；旧版 dispose 不可等待时，重试允许线程完成退出。
      rmSync(directory, { recursive: true, force: true, maxRetries: 20, retryDelay: 25 });
    }
  };
}

const gracefulClose = `
  mark('close');
  setTimeout(() => {
    mark('database-closed');
    reply(message.id, { closed: true });
    // ACK 后仍有一个真实异步尾部任务，验证 dispose 必须等待线程退出而非只等 ACK。
    setTimeout(() => { mark('finished'); parentPort.close(); }, 40);
  }, 40);
`;

test('dispose waits for cleanup acknowledgement and the worker to finish', async () => {
  const run = fixture(gracefulClose);
  try {
    await run.client.request('ready');
    const closing = run.client.dispose();
    assert.ok(closing instanceof Promise, 'dispose must expose completion of worker shutdown');
    await closing;
    assert.deepEqual(run.events(), ['close', 'database-closed', 'finished']);
  } finally { await run.cleanup(); }
});

test('repeated disposal shares one promise and rejects requests while closing', async () => {
  const run = fixture(gracefulClose);
  try {
    await run.client.request('ready');
    const closing = run.client.dispose();
    assert.ok(closing instanceof Promise);
    assert.equal(run.client.dispose(), closing);
    await assert.rejects(run.client.request('ready'), /关闭|停止/);
    await closing;
    assert.equal(run.client.dispose(), closing);
    assert.equal(run.events().filter(event => event === 'close').length, 1);
  } finally { await run.cleanup(); }
});

test('closing promptly rejects an outstanding request without waiting for the query timeout', async () => {
  const run = fixture(gracefulClose);
  try {
    await run.client.request('ready');
    const pending = run.client.request('hold');
    // 在触发关闭前注册拒绝处理，避免测试本身制造 unhandledRejection。
    const rejected = assert.rejects(pending, /关闭|停止/);
    assert.deepEqual(await run.client.request('ready'), { holding: true });
    const closing = run.client.dispose();
    assert.ok(closing instanceof Promise);
    await rejected;
    assert.equal(run.events().includes('finished'), false);
    await closing;
  } finally { await run.cleanup(); }
});

test('a worker ignoring close is terminated after the bounded shutdown grace period', { timeout: 10_000 }, async () => {
  const run = fixture("mark('ignored');");
  try {
    await run.client.request('ready');
    const started = performance.now();
    const closing = run.client.dispose();
    assert.ok(closing instanceof Promise);
    await closing;
    const elapsed = performance.now() - started;
    assert.ok(elapsed >= 4_500, `shutdown terminated before the five-second grace period: ${elapsed}`);
    assert.ok(elapsed < 9_000, `shutdown did not complete within its bound: ${elapsed}`);
    assert.deepEqual(run.events(), ['ignored']);
  } finally { await run.cleanup(); }
});

test('a failed close acknowledgement falls back to termination without hanging', { timeout: 3_000 }, async () => {
  const run = fixture("mark('failed'); parentPort.postMessage({ id: message.id, ok: false, error: 'synthetic close failure' });");
  try {
    await run.client.request('ready');
    const closing = run.client.dispose();
    assert.ok(closing instanceof Promise);
    await closing;
    assert.deepEqual(run.events(), ['failed']);
  } finally { await run.cleanup(); }
});

test('an unexpected worker error rejects pending requests and disposal remains awaitable', { timeout: 3_000 }, async () => {
  const run = fixture(gracefulClose);
  try {
    await run.client.request('ready');
    await assert.rejects(run.client.request('crash'), /synthetic worker failure/);
    const closing = run.client.dispose();
    assert.ok(closing instanceof Promise);
    await closing;
    assert.equal(run.client.dispose(), closing);
  } finally { await run.cleanup(); }
});

/** 包装真实 SQLite close 和消息边界，观察成功关闭发生在 ACK 之前，而非依赖线程回收。 */
function productionFixture(failClose = false) {
  const directory = mkdtempSync(path.join(os.tmpdir(), 'sqlite-msgpack-real-close-'));
  const databasePath = path.join(directory, 'synthetic.db');
  const marker = path.join(directory, 'events.txt');
  const bootstrap = path.join(directory, 'bootstrap.cjs');
  const database = new DatabaseSync(databasePath);
  database.exec('CREATE TABLE sample (id INTEGER PRIMARY KEY)');
  database.close();
  writeFileSync(marker, '');
  writeFileSync(bootstrap, `
    const { DatabaseSync } = require('node:sqlite');
    const { parentPort, workerData } = require('node:worker_threads');
    const { appendFileSync } = require('node:fs');
    const mark = value => appendFileSync(workerData.marker, value + '\\n');
    const originalClose = DatabaseSync.prototype.close;
    DatabaseSync.prototype.close = function () {
      if (workerData.failClose) throw new Error('synthetic close failure');
      const result = originalClose.call(this);
      mark('closed');
      return result;
    };
    const originalPost = parentPort.postMessage;
    parentPort.postMessage = function (message) {
      if (message.ok && message.data?.closed === true) mark('ack');
      return originalPost.call(this, message);
    };
    require(workerData.workerModule);
  `);
  const worker = new Worker(bootstrap, { workerData: { databasePath, rules: [], marker, failClose, workerModule: path.resolve('dist/worker.cjs') } });
  const exited = once(worker, 'exit');
  return {
    worker, exited,
    events: () => readFileSync(marker, 'utf8').trim().split('\n').filter(Boolean),
    async cleanup() {
      await worker.terminate();
      await exited;
      rmSync(directory, { recursive: true, force: true });
    }
  };
}

test('the production worker closes SQLite before acknowledgement and exits naturally', { timeout: 5_000 }, async () => {
  const run = productionFixture();
  try {
    let response = once(run.worker, 'message');
    run.worker.postMessage({ id: 1, method: 'tables', args: [] });
    assert.deepEqual((await response)[0], { id: 1, ok: true, data: [{ name: 'sample' }] });
    response = once(run.worker, 'message');
    run.worker.postMessage({ id: 2, method: 'close', args: [] });
    assert.deepEqual((await response)[0], { id: 2, ok: true, data: { closed: true } });
    assert.deepEqual(await run.exited, [0]);
    // 必须比较线程内记录的顺序；父线程收到 ACK 时再查状态可能掩盖先回复后关闭的竞态。
    assert.deepEqual(run.events(), ['closed', 'ack']);
  } finally { await run.cleanup(); }
});

test('the production worker never acknowledges success when SQLite close fails', { timeout: 5_000 }, async () => {
  const run = productionFixture(true);
  const replies: unknown[] = [];
  run.worker.on('message', message => replies.push(message));
  try {
    let response = once(run.worker, 'message');
    run.worker.postMessage({ id: 1, method: 'tables', args: [] });
    assert.deepEqual((await response)[0], { id: 1, ok: true, data: [{ name: 'sample' }] });
    response = once(run.worker, 'message');
    run.worker.postMessage({ id: 2, method: 'close', args: [] });
    assert.deepEqual((await response)[0], { id: 2, ok: false, error: 'synthetic close failure' });
    await run.worker.terminate();
    await run.exited;
    assert.deepEqual(run.events(), []);
    assert.equal(replies.length, 2, 'a failed close must not later emit a success acknowledgement');
  } finally { await run.cleanup(); }
});
