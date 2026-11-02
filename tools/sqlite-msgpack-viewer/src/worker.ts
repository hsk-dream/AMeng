import { parentPort, workerData } from 'node:worker_threads';
import { SqliteReader } from './database';
import type { DecoderRule } from './types';

// SQLite 同步查询只在专用线程中运行；正常退出必须先显式关闭连接并回复确认。
const reader = new SqliteReader(workerData.databasePath, workerData.rules as DecoderRule[]);
let closing = false;
parentPort!.on('message', (message: { id: number; method: string; args: unknown[] }) => {
  if (closing) return;
  if (message.method === 'close') {
    closing = true;
    try {
      reader.close();
      parentPort!.postMessage({ id: message.id, ok: true, data: { closed: true } });
      // 消息端口关闭后线程自然退出，主机无需在成功路径上强行打断 JavaScript。
      parentPort!.close();
    } catch (error) {
      // 不伪报关闭成功；主机收到失败后强制终止，关闭计时器也提供失联兜底。
      parentPort!.postMessage({ id: message.id, ok: false, error: error instanceof Error ? error.message : String(error) });
    }
    return;
  }
  try {
    let data: unknown;
    const args = message.args;
    switch (message.method) {
      case 'tables': data = reader.listTables(); break;
      case 'page': data = reader.readPage(args[0] as string, args[1] as number, args[2] as number); break;
      case 'cell': data = reader.inspectCell(args[0] as string, args[1] as number, args[2] as string); break;
      case 'rules': reader.setRules(args[0] as DecoderRule[]); data = { success: true }; break;
      default: throw new Error('不支持的数据库查看操作。');
    }
    parentPort!.postMessage({ id: message.id, ok: true, data });
  } catch (error) {
    parentPort!.postMessage({ id: message.id, ok: false, error: error instanceof Error ? error.message : String(error) });
  }
});
// 端口意外关闭时尽力释放连接；强制终止不能依赖此 JavaScript 回调执行。
parentPort!.on('close', () => reader.close());
