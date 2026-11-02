import { Worker } from 'node:worker_threads';
import type { DecoderRule } from './types';

/** 每个面板绑定一个数据库；消息不允许临时改路径或执行任意 SQL。 */
export class DatabaseWorker {
  private worker: Worker;
  private serial = 0;
  private closed = false;
  private exited = false;
  private terminating = false;
  private closeRequestId: number | undefined;
  private closeTimer: ReturnType<typeof setTimeout> | undefined;
  private finishExit!: () => void;
  // 所有关闭入口共享同一个完成信号，只有线程退出后才通知调用方清理结束。
  private readonly completion = new Promise<void>(resolve => { this.finishExit = resolve; });
  private pending = new Map<number, { resolve: (value: unknown) => void; reject: (error: Error) => void; timer: ReturnType<typeof setTimeout> }>();

  constructor(workerPath: string, databasePath: string, rules: DecoderRule[]) {
    this.worker = new Worker(workerPath, { workerData: { databasePath, rules } });
    this.worker.on('message', (reply: { id: number; ok: boolean; data?: unknown; error?: string }) => {
      if (reply.id === this.closeRequestId) {
        // 正常确认后等待工作线程自行退出；关闭失败则进入强制终止兜底。
        if (!reply.ok || (reply.data as { closed?: boolean } | undefined)?.closed !== true) {
          this.stop(new Error(reply.error || '数据库未确认关闭。'));
        }
        return;
      }
      const request = this.pending.get(reply.id);
      if (!request) return;
      clearTimeout(request.timer);
      this.pending.delete(reply.id);
      if (reply.ok) request.resolve(reply.data);
      else request.reject(new Error(reply.error || '读取数据库失败。'));
    });
    this.worker.on('error', error => this.stop(error instanceof Error ? error : new Error(String(error))));
    this.worker.on('exit', code => {
      this.exited = true;
      this.closed = true;
      clearTimeout(this.closeTimer);
      this.rejectPending(new Error(`数据库工作线程已退出（${code}），请重新打开查看器。`));
      this.finishExit();
    });
  }

  request<T>(method: string, args: unknown[] = []): Promise<T> {
    if (this.closed) return Promise.reject(new Error('连接已关闭，请重新打开 MessagePack 查看器。'));
    if (this.pending.size >= 32) return Promise.reject(new Error('操作过于频繁，请等待当前查询完成。'));
    const id = ++this.serial;
    return new Promise<T>((resolve, reject) => {
      // 不允许异常数据库或锁等待无限占用线程；超时后释放整条连接。
      const timer = setTimeout(() => this.stop(new Error('数据库操作超过 15 秒，已停止；请重新打开查看器。')), 15_000);
      this.pending.set(id, { resolve: value => resolve(value as T), reject, timer });
      try { this.worker.postMessage({ id, method, args }); }
      catch (error) {
        // 发送失败的请求没有回复；同步移除，避免遗留定时器误终止后续查询。
        clearTimeout(timer);
        this.pending.delete(id);
        reject(error);
      }
    });
  }

  private rejectPending(error: Error): void {
    for (const pending of this.pending.values()) { clearTimeout(pending.timer); pending.reject(error); }
    this.pending.clear();
  }

  /** 仅用于错误或超时；正常关闭不经过 terminate，保留 SQLite 显式关闭的机会。 */
  private stop(error: Error): void {
    this.closed = true;
    clearTimeout(this.closeTimer);
    this.rejectPending(error);
    if (this.exited || this.terminating) return;
    this.terminating = true;
    void this.worker.terminate();
  }

  dispose(): Promise<void> {
    if (this.closed) return this.completion;
    this.closed = true;
    this.rejectPending(new Error('查看器已关闭。'));
    this.closeRequestId = ++this.serial;
    // 查询可能占用工作线程，因此关闭期限涵盖排队、db.close() 和线程自然退出。
    this.closeTimer = setTimeout(() => this.stop(new Error('数据库关闭超过 5 秒，已强制停止。')), 5_000);
    try { this.worker.postMessage({ id: this.closeRequestId, method: 'close', args: [] }); }
    catch (error) { this.stop(error instanceof Error ? error : new Error(String(error))); }
    return this.completion;
  }
}
