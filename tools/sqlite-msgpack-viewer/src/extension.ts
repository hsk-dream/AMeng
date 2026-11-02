import * as vscode from 'vscode';
import { readFile } from 'node:fs/promises';
import { randomBytes } from 'node:crypto';
import path from 'node:path';
import { DatabaseWorker } from './worker-client';
import { normalizeRules, setColumnRule } from './configuration';
import { registerSidebar } from './sidebar';
import type { CellDetails, DecoderName, DecoderRule, TablePage } from './types';

const VIEW_TYPE = 'sqliteMsgpack.viewer';
const JSON_SCHEME = 'sqlite-msgpack-json';
// 包含已关面板但尚未退出的线程，扩展停用时也必须等待它们完成关闭。
const databaseWorkers = new Set<DatabaseWorker>();
const detachedPanels = new Set<vscode.WebviewPanel>();
type CellIdentity = { pageId: string; rowIndex: number; column: string };
type DetailViewState = { activeTab: string; fields?: unknown };

/** 只在会话内传递展示偏好；限制大小，避免把详情正文作为窗口状态反复复制。 */
function detailViewState(value: unknown): DetailViewState | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const state = value as Record<string, unknown>;
  if (!['json', 'raw', 'hex', 'fields'].includes(String(state.activeTab))) return undefined;
  const serialized = JSON.stringify({ activeTab: state.activeTab, fields: state.fields });
  if (serialized.length > 160 * 1024) return undefined;
  return JSON.parse(serialized) as DetailViewState;
}

function getRules(uri: vscode.Uri): DecoderRule[] {
  return normalizeRules(vscode.workspace.getConfiguration('sqliteMsgpack', uri).get('columnDecoders', []));
}

function textField(value: unknown, name: string): string {
  if (typeof value !== 'string' || value.length > 2048 || !value) throw new Error(`${name} 无效。`);
  return value;
}

function integerField(value: unknown, name: string, maximum: number): number {
  if (typeof value !== 'number' || !Number.isSafeInteger(value) || value < 0 || value > maximum) throw new Error(`${name} 无效。`);
  return value;
}

/** 虚拟 JSON 文档没有写回实现，编辑器只能读取；关闭后释放内存中的聊天内容。 */
class DecodedDocuments implements vscode.Disposable {
  private contents = new Map<string, string>();
  private serial = 0;
  private registrations: vscode.Disposable[];
  constructor() {
    this.registrations = [
      vscode.workspace.registerTextDocumentContentProvider(JSON_SCHEME, {
        provideTextDocumentContent: uri => this.contents.get(uri.toString()) ?? '此解码结果已关闭，请重新打开。'
      }),
      vscode.workspace.onDidCloseTextDocument(document => {
        if (document.uri.scheme === JSON_SCHEME) this.contents.delete(document.uri.toString());
      })
    ];
  }
  async open(json: string, title: string): Promise<void> {
    const safeTitle = title.replace(/[^\p{L}\p{N}_.-]/gu, '_').slice(0, 120);
    const uri = vscode.Uri.from({ scheme: JSON_SCHEME, path: `/${++this.serial}/${safeTitle}.json` });
    this.contents.set(uri.toString(), json);
    try {
      const document = await vscode.workspace.openTextDocument(uri);
      await vscode.window.showTextDocument(document, { viewColumn: vscode.ViewColumn.Beside, preview: false });
    } catch (error) { this.contents.delete(uri.toString()); throw error; }
  }
  dispose(): void { this.contents.clear(); for (const item of this.registrations) item.dispose(); }
}

// 此 VS Code 接口表示界面没有保存入口；底层 SQLite 仍使用读写连接维护 WAL。
class ViewerProvider implements vscode.CustomReadonlyEditorProvider {
  constructor(private context: vscode.ExtensionContext, private documents: DecodedDocuments) {}

  async openCustomDocument(uri: vscode.Uri): Promise<vscode.CustomDocument> {
    if (uri.scheme !== 'file') throw new Error('当前版本只支持本机或远程扩展主机可直接读取的文件。');
    return { uri, dispose() {} };
  }

  async resolveCustomEditor(document: vscode.CustomDocument, panel: vscode.WebviewPanel): Promise<void> {
    const uri = document.uri;
    const database = uri.fsPath;
    const client = new DatabaseWorker(path.join(this.context.extensionPath, 'dist', 'worker.cjs'), database, getRules(uri));
    databaseWorkers.add(client);
    let disposed = false;
    let currentPage: TablePage | undefined;
    let child: vscode.WebviewPanel | undefined;
    let selectionVersion = 0;
    let selected: CellIdentity | undefined;
    let selectedDetails: CellDetails | undefined;
    let viewState: DetailViewState | undefined;
    const registrations: vscode.Disposable[] = [];
    panel.title = `MessagePack · ${path.basename(database)}`;
    panel.webview.options = { enableScripts: true, localResourceRoots: [this.context.extensionUri] };
    const dispose = (): Promise<void> => {
      if (disposed) return client.dispose();
      disposed = true;
      child?.dispose();
      for (const item of registrations) item.dispose();
      const closing = client.dispose();
      void closing.then(() => databaseWorkers.delete(client));
      return closing;
    };
    panel.onDidDispose(dispose);
    this.context.subscriptions.push({ dispose });
    const post = (message: unknown) => disposed ? Promise.resolve(false) : Promise.resolve(panel.webview.postMessage(message));

    const initializeHtml = async (target: vscode.WebviewPanel): Promise<void> => {
      const template = await readFile(path.join(this.context.extensionPath, 'media', 'viewer.html'), 'utf8');
      if (disposed || (target !== panel && target !== child)) return;
      const scriptUri = target.webview.asWebviewUri(vscode.Uri.joinPath(this.context.extensionUri, 'dist', 'webview.js')).toString();
      const styleUri = target.webview.asWebviewUri(vscode.Uri.joinPath(this.context.extensionUri, 'media', 'viewer.css')).toString();
      const values: Record<string, string> = { cspSource: target.webview.cspSource, nonce: randomBytes(24).toString('hex'), scriptUri, styleUri };
      target.webview.html = template.replace(/\{\{(cspSource|nonce|scriptUri|styleUri)\}\}/g, (_match, key: string) => values[key].replaceAll('&', '&amp;').replaceAll('"', '&quot;'));
    };
    const updateChild = async (includeState = false): Promise<void> => {
      if (!child || disposed) return;
      await child.webview.postMessage({ type: 'detailUpdate', details: selectedDetails ?? null, identity: selected ?? null,
        contextKey: selectedDetails ? JSON.stringify([database, selectedDetails.table, selectedDetails.column]) : '',
        title: selectedDetails ? `${selectedDetails.column} · 第 ${(currentPage?.offset ?? 0) + selectedDetails.row + 1} 行` : '单元格详情',
        // 只有首次交接带偏好；后续数据更新不能回滚子窗口刚做的字段选择。
        ...(includeState ? { viewState } : {}) });
    };
    const clearSelection = (): number => {
      selected = undefined; selectedDetails = undefined;
      void updateChild();
      return ++selectionVersion;
    };
    const identity = (message: Record<string, unknown>): CellIdentity => ({
      pageId: textField(message.pageId, '分页令牌'), rowIndex: integerField(message.rowIndex, '行号', 99), column: textField(message.column, '列名')
    });
    const inspect = (message: Record<string, unknown>) => {
      const cell = identity(message);
      return client.request<CellDetails>('cell', [cell.pageId, cell.rowIndex, cell.column]);
    };
    const outputJson = async (message: Record<string, unknown>, fromChild: boolean): Promise<void> => {
      if (fromChild) {
        const cell = identity(message);
        if (!selected || cell.pageId !== selected.pageId || cell.rowIndex !== selected.rowIndex || cell.column !== selected.column) {
          throw new Error('所选单元格已变化，请选择后重试。');
        }
      }
      const version = selectionVersion;
      const details = await inspect(message);
      if (fromChild && version !== selectionVersion) throw new Error('所选单元格已变化，请选择后重试。');
      if (!details.json) throw new Error(details.error || '此单元格没有成功解码的 JSON。');
      if (message.type === 'openJson') await this.documents.open(details.json, `${details.table}.${details.column}`);
      else await vscode.env.clipboard.writeText(details.json);
    };
    const detach = async (): Promise<void> => {
      if (child) { child.reveal(); return; }
      const target = vscode.window.createWebviewPanel('sqliteMsgpack.details', `单元格详情 · ${path.basename(database)}`, vscode.ViewColumn.Beside,
        { enableScripts: true, retainContextWhenHidden: true, localResourceRoots: [this.context.extensionUri] });
      child = target;
      detachedPanels.add(target);
      const childRegistrations: vscode.Disposable[] = [];
      childRegistrations.push(target.onDidDispose(() => {
        detachedPanels.delete(target);
        for (const registration of childRegistrations) registration.dispose();
        if (child !== target) return;
        child = undefined;
        // 关闭窗口和点击嵌回使用同一路径，保留最后一次字段选择与页签。
        if (!disposed) void post({ type: 'detailMode', detached: false, viewState });
      }));
      childRegistrations.push(target.webview.onDidReceiveMessage(async (input: unknown) => {
        if (disposed || child !== target || !input || typeof input !== 'object') return;
        const message = input as Record<string, unknown>;
        if (message.type === 'ready') {
          await target.webview.postMessage({ type: 'init', mode: 'detail', fileName: path.basename(database), database });
          await updateChild(true); return;
        }
        if (message.type === 'detailViewState') {
          viewState = detailViewState(message.viewState) ?? viewState; return;
        }
        if (!Number.isSafeInteger(message.id) || (message.id as number) < 0) return;
        try {
          if (message.type === 'dockDetails') {
            viewState = detailViewState(message.viewState) ?? viewState;
            await target.webview.postMessage({ id: message.id, ok: true, data: { success: true } });
            target.dispose();
            if (!disposed) panel.reveal();
            return;
          }
          if (message.type !== 'openJson' && message.type !== 'copyJson') throw new Error('详情窗口仅允许查看当前单元格。');
          await outputJson(message, true);
          if (child === target) await target.webview.postMessage({ id: message.id, ok: true, data: { success: true } });
        } catch (error) {
          if (child === target) await target.webview.postMessage({ id: message.id, ok: false, error: (error instanceof Error ? error.message : String(error)).slice(0, 2000) });
        }
      }));
      try {
        await post({ type: 'detailMode', detached: true, viewState });
        await initializeHtml(target);
        // 命令只作用于仍处于活动状态的子面板，避免异步等待后移动了用户切换到的编辑器。
        const commands = await vscode.commands.getCommands(true);
        if (!disposed && child === target && target.active && commands.includes('workbench.action.moveEditorToNewWindow')) {
          try { await vscode.commands.executeCommand('workbench.action.moveEditorToNewWindow'); }
          catch { await vscode.window.showInformationMessage('详情已在独立标签页打开，可拖出 VS Code 主窗口。'); }
        }
      } catch (error) { target.dispose(); throw error; }
    };

    // 规则变化会使旧分页令牌失效，页面必须重新读取，不能继续显示旧解码结果。
    registrations.push(vscode.workspace.onDidChangeConfiguration(async event => {
      if (!event.affectsConfiguration('sqliteMsgpack.columnDecoders', uri)) return;
      try {
        currentPage = undefined;
        clearSelection();
        await client.request('rules', [getRules(uri)]);
        await post({ type: 'configurationChanged' });
      } catch (error) { await post({ type: 'configurationChanged', error: error instanceof Error ? error.message : String(error) }); }
    }));

    registrations.push(panel.webview.onDidReceiveMessage(async (input: unknown) => {
      if (disposed || !input || typeof input !== 'object') return;
      const message = input as Record<string, unknown>;
      if (message.type === 'ready') {
        await post({ type: 'init', mode: 'main', fileName: path.basename(database), database });
        if (child) await post({ type: 'detailMode', detached: true, viewState });
        return;
      }
      if (message.type === 'detailViewState') {
        // 主详情隐藏期间以子窗口为准，忽略主窗口切换单元格产生的过时偏好。
        if (!child) viewState = detailViewState(message.viewState) ?? viewState;
        return;
      }
      if (!Number.isSafeInteger(message.id) || (message.id as number) < 0) return;
      try {
        let data: unknown;
        switch (message.type) {
          case 'tables':
            // 刷新可能返回空表清单或失败，不能依赖后续 page 请求才清除旧详情。
            currentPage = undefined; clearSelection();
            data = await client.request('tables'); break;
          case 'page': {
            const table = textField(message.table, '表名');
            const offset = integerField(message.offset ?? 0, '起始行', 1_000_000_000);
            const limit = integerField(message.limit ?? 50, '每页行数', 100);
            if (limit === 0) throw new Error('每页行数必须大于零。');
            currentPage = undefined;
            const version = clearSelection();
            const page = await client.request<TablePage>('page', [table, offset, limit]);
            if (version === selectionVersion) currentPage = page;
            data = page;
            break;
          }
          case 'cell': {
            const cell = identity(message);
            const version = clearSelection();
            const details = await inspect(message);
            if (version === selectionVersion && !disposed) {
              selected = cell; selectedDetails = details;
              await updateChild();
            }
            data = details; break;
          }
          case 'detachDetails':
            if (!child) viewState = detailViewState(message.viewState) ?? viewState;
            await detach(); data = { success: true }; break;
          case 'configure': {
            const table = textField(message.table, '表名');
            const column = textField(message.column, '列名');
            if (!currentPage || currentPage.table !== table || !currentPage.columns.some(item => item.name === column)) {
              throw new Error('表或列已变化，请刷新后再设置。');
            }
            const options: { label: string; description: string; decoder: DecoderName }[] = [
              { label: 'LangGraph MessagePack', description: '展开 HumanMessage、AIMessage 等对象', decoder: 'langgraph' },
              { label: 'MessagePack', description: '普通 MessagePack，未知扩展保留原始内容', decoder: 'msgpack' },
              { label: 'JSON（UTF-8）', description: '用于 checkpoints.metadata 等 JSON 字节', decoder: 'json' },
              { label: '自动（同行 type 列）', description: 'msgpack 使用 LangGraph 解码，json 使用 JSON 解码', decoder: 'auto' },
              { label: '原始数据', description: '关闭这一列的自动解码', decoder: 'none' }
            ];
            const selected = await vscode.window.showQuickPick(options, { title: `${table}.${column}：选择解码方式` });
            if (selected && !disposed) {
              const config = vscode.workspace.getConfiguration('sqliteMsgpack', uri);
              const nextRules = setColumnRule(getRules(uri), { database: database.replaceAll('\\', '/'), table, column, decoder: selected.decoder });
              const target = vscode.workspace.getWorkspaceFolder(uri) ? vscode.ConfigurationTarget.WorkspaceFolder : vscode.ConfigurationTarget.Global;
              await config.update('columnDecoders', nextRules, target);
            }
            data = { success: true };
            break;
          }
          case 'openJson':
          case 'copyJson': {
            // 只接受已选单元格身份；不接收页面传来的任意路径或待执行内容。
            await outputJson(message, false);
            data = { success: true };
            break;
          }
          default: throw new Error('不支持此操作；查看器仅允许读取数据库。');
        }
        await post({ id: message.id, ok: true, data });
      } catch (error) {
        await post({ id: message.id, ok: false, error: (error instanceof Error ? error.message : String(error)).slice(0, 2000) });
      }
    }));

    try {
      await initializeHtml(panel);
    } catch (error) { await dispose(); throw error; }
  }
}

export function activate(context: vscode.ExtensionContext): void {
  // 活动栏只注册设置入口；默认关联和解码规则均由用户操作后写入选定作用域。
  registerSidebar(context);
  const documents = new DecodedDocuments();
  context.subscriptions.push(documents);
  context.subscriptions.push(vscode.window.registerCustomEditorProvider(VIEW_TYPE, new ViewerProvider(context, documents), {
    webviewOptions: { retainContextWhenHidden: true }, supportsMultipleEditorsPerDocument: true
  }));
  context.subscriptions.push(vscode.commands.registerCommand('sqliteMsgpack.open', async (selected?: vscode.Uri) => {
    try {
      const uri = selected ?? (await vscode.window.showOpenDialog({ canSelectMany: false, openLabel: '打开数据库查看器', filters: { SQLite: ['db', 'sqlite', 'sqlite3'] } }))?.[0];
      if (uri) await vscode.commands.executeCommand('vscode.openWith', uri, VIEW_TYPE);
    } catch (error) { await vscode.window.showErrorMessage(error instanceof Error ? error.message : String(error)); }
  }));
}

/** VS Code 不等待 subscriptions 内的异步 dispose；停用入口明确等待数据库线程退出。 */
export async function deactivate(): Promise<void> {
  for (const panel of detachedPanels) panel.dispose();
  detachedPanels.clear();
  await Promise.all([...databaseWorkers].map(client => client.dispose()));
  databaseWorkers.clear();
}
