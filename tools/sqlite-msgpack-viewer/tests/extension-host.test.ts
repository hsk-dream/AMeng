import assert from 'node:assert/strict';
import { test } from 'node:test';
import Module from 'node:module';
import path from 'node:path';
import os from 'node:os';
import { mkdtempSync, rmSync, readFileSync } from 'node:fs';
import { DatabaseSync } from 'node:sqlite';
import { encode } from '@msgpack/msgpack';

test('extension opens its own read-only panel and decodes a selected cell through a real worker', async () => {
  const temporary = mkdtempSync(path.join(os.tmpdir(), 'sqlite-msgpack-host-'));
  const databasePath = path.join(temporary, 'ameng_checkpoints.db');
  const db = new DatabaseSync(databasePath);
  db.exec('CREATE TABLE checkpoints (type TEXT, checkpoint BLOB, metadata BLOB)');
  db.prepare('INSERT INTO checkpoints VALUES (?, ?, ?)').run('msgpack', encode({ messages: [{ content: '合成测试消息' }] }), Buffer.from('{"step":1}'));
  db.close();
  let provider: any;
  let receive: (message: unknown) => unknown = () => {};
  let disposePanel: () => void | Promise<void> = () => {};
  const responses: any[] = [];
  const commands = new Map<string, (...args: any[]) => any>();
  const children: any[] = [];
  const executed: string[] = [];
  const makeChild = () => {
    const messages: any[] = [];
    let receiver: any = () => {};
    let closer: any = () => {};
    const child = {
      messages, active: true, closed: false,
      webview: { html: '', options: {}, cspSource: 'vscode-webview:', asWebviewUri: (value: any) => value,
        postMessage: async (message: any) => { messages.push(message); return true; },
        onDidReceiveMessage: (fn: any) => { receiver = fn; return disposable(); } },
      onDidDispose: (fn: any) => { closer = fn; return disposable(); },
      receive: (message: any) => receiver(message), reveal() {},
      dispose() { if (!this.closed) { this.closed = true; closer(); } }
    };
    children.push(child); return child;
  };
  const virtualProviders = new Map<string, any>();
  const disposables: { dispose(): void | Promise<void> }[] = [];
  const manifest = JSON.parse(readFileSync('package.json', 'utf8'));
  const uri = (filePath: string) => ({ scheme: 'file', fsPath: filePath, path: filePath, toString: () => `file:${filePath}` });
  const disposable = () => ({ dispose() {} });
  class EventEmitter {
    event = () => disposable();
    fire() {}
    dispose() {}
  }
  const vscode = {
    EventEmitter,
    TreeItem: class { constructor(public label: string, public collapsibleState: number) {} },
    TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
    TreeItemCheckboxState: { Unchecked: 0, Checked: 1 },
    ThemeIcon: class { constructor(public id: string) {} },
    Uri: { file: uri, joinPath: (base: any, ...parts: string[]) => uri(path.join(base.fsPath, ...parts)), from: (parts: any) => ({ ...parts, toString: () => `${parts.scheme}:${parts.path}` }) },
    ViewColumn: { Beside: 2 }, ConfigurationTarget: { WorkspaceFolder: 3, Workspace: 2, Global: 1 },
    workspace: {
      isTrusted: true,
      getConfiguration: () => ({
        get: (key: string, fallback?: unknown) => key === 'columnDecoders' ? manifest.contributes.configuration.properties['sqliteMsgpack.columnDecoders'].default : fallback,
        inspect: (key: string) => ({ defaultValue: key === 'columnDecoders' ? manifest.contributes.configuration.properties['sqliteMsgpack.columnDecoders'].default : key === 'showContextMenu' ? true : {} })
      }),
      getWorkspaceFolder: () => undefined,
      onDidChangeConfiguration: disposable,
      onDidChangeWorkspaceFolders: disposable,
      registerTextDocumentContentProvider: (scheme: string, content: any) => { virtualProviders.set(scheme, content); return disposable(); },
      onDidCloseTextDocument: disposable,
      openTextDocument: async (value: any) => ({ uri: value })
    },
    window: {
      registerTreeDataProvider: (_id: string, _provider: unknown) => disposable(),
      createTreeView: (_id: string, _options: unknown) => ({ ...disposable(), onDidChangeCheckboxState: disposable }),
      registerCustomEditorProvider: (name: string, value: any) => { assert.equal(name, 'sqliteMsgpack.viewer'); provider = value; return disposable(); },
      showTextDocument: async () => {}, showErrorMessage: async () => {},
      showOpenDialog: async () => undefined, showQuickPick: async () => undefined,
      createWebviewPanel: makeChild, showInformationMessage: async () => {}
    },
    commands: { registerCommand: (name: string, command: any) => { commands.set(name, command); return disposable(); },
      getCommands: async () => ['workbench.action.moveEditorToNewWindow'],
      executeCommand: async (command: string) => { executed.push(command); } },
    env: { clipboard: { writeText: async () => {} } }
  };
  const moduleLoader = Module as unknown as { _load: (name: string, ...args: any[]) => any };
  const originalLoad = moduleLoader._load;
  moduleLoader._load = function (name, ...args) { return name === 'vscode' ? vscode : originalLoad.call(this, name, ...args); };
  try {
    const extension = await import('../src/extension.js');
    await extension.activate({ extensionPath: process.cwd(), extensionUri: uri(process.cwd()), subscriptions: disposables } as any);
    assert.ok(commands.has('sqliteMsgpack.open'));
    const document = await provider.openCustomDocument(uri(databasePath));
    const panel = {
      webview: { html: '', cspSource: 'vscode-webview:', asWebviewUri: (value: any) => value, postMessage: async (value: unknown) => { responses.push(value); return true; }, onDidReceiveMessage: (fn: any) => { receive = fn; return disposable(); }, options: {} },
      onDidDispose: (fn: any) => { disposePanel = fn; return disposable(); }, title: '', reveal() {}
    };
    await provider.resolveCustomEditor(document, panel);
    assert.match(panel.webview.html, /Content-Security-Policy/);
    await receive({ type: 'ready' });
    assert.ok(responses.some(item => item.type === 'init'));
    await receive({ id: 1, type: 'tables' });
    assert.deepEqual(responses.find(item => item.id === 1).data, [{ name: 'checkpoints' }]);
    await receive({ id: 2, type: 'page', table: 'checkpoints', offset: 0, limit: 50 });
    const page = responses.find(item => item.id === 2).data;
    await receive({ id: 3, type: 'cell', pageId: page.pageId, rowIndex: 0, column: 'checkpoint' });
    assert.equal(JSON.parse(responses.find(item => item.id === 3).data.json).messages[0].content, '合成测试消息');
    await receive({ id: 4, type: 'openJson', pageId: page.pageId, rowIndex: 0, column: 'checkpoint' });
    assert.equal(responses.find(item => item.id === 4).ok, true);
    await receive({ id: 5, type: 'executeSQL', sql: 'DROP TABLE checkpoints' });
    assert.equal(responses.find(item => item.id === 5).ok, false);
    // 独立详情共享同一选择与连接；切页清空旧数据，嵌回只传显示偏好。
    const viewState = { activeTab: 'fields', fields: { contexts: [] } };
    await receive({ id: 7, type: 'detachDetails', viewState });
    assert.equal(responses.find(item => item.id === 7).ok, true);
    assert.equal(children.length, 1);
    const child = children[0];
    assert.match(child.webview.html, /Content-Security-Policy/);
    await child.receive({ type: 'ready' });
    assert.equal(child.messages.find((item: any) => item.type === 'init').mode, 'detail');
    assert.deepEqual(child.messages.findLast((item: any) => item.type === 'detailUpdate').viewState, viewState);
    assert.equal(JSON.parse(child.messages.findLast((item: any) => item.type === 'detailUpdate').details.json).messages[0].content, '合成测试消息');
    assert.ok(executed.includes('workbench.action.moveEditorToNewWindow'));
    await receive({ id: 8, type: 'detachDetails', viewState });
    assert.equal(children.length, 1, '重复弹出应复用现有详情窗口');
    await child.receive({ id: 1, type: 'tables' });
    assert.equal(child.messages.find((item: any) => item.id === 1).ok, false, '详情窗口不能读取任意表');
    await child.receive({ id: 2, type: 'copyJson', pageId: page.pageId, rowIndex: 0, column: 'checkpoint' });
    assert.equal(child.messages.find((item: any) => item.id === 2).ok, true);
    await receive({ id: 16, type: 'tables' });
    assert.equal(child.messages.findLast((item: any) => item.type === 'detailUpdate').details, null, '刷新表清单立即清空旧详情，即使之后没有 page 请求');
    await receive({ id: 9, type: 'page', table: 'checkpoints', offset: 0, limit: 50 });
    assert.equal(child.messages.findLast((item: any) => item.type === 'detailUpdate').details, null);
    await child.receive({ id: 3, type: 'copyJson', pageId: page.pageId, rowIndex: 0, column: 'checkpoint' });
    assert.equal(child.messages.find((item: any) => item.id === 3).ok, false, '换页后不能复制旧单元格');
    const nextPage = responses.find(item => item.id === 9).data;
    await receive({ id: 10, type: 'cell', pageId: nextPage.pageId, rowIndex: 0, column: 'metadata' });
    assert.equal(child.messages.findLast((item: any) => item.type === 'detailUpdate').details.column, 'metadata');
    const childState = { activeTab: 'raw', fields: {} };
    await child.receive({ type: 'detailViewState', viewState: childState });
    await receive({ type: 'detailViewState', viewState });
    child.dispose();
    assert.deepEqual(responses.filter(item => item.type === 'detailMode').at(-1), { type: 'detailMode', detached: false, viewState: childState });
    await receive({ id: 11, type: 'detachDetails', viewState: childState });
    await children[1].receive({ type: 'ready' });
    await children[1].receive({ id: 4, type: 'dockDetails', viewState });
    assert.equal(children[1].closed, true);
    assert.equal(responses.filter(item => item.type === 'detailMode').at(-1).detached, false);
    await receive({ id: 12, type: 'detachDetails', viewState });
    await Promise.all([
      receive({ id: 13, type: 'cell', pageId: nextPage.pageId, rowIndex: 0, column: 'checkpoint' }),
      receive({ id: 14, type: 'cell', pageId: nextPage.pageId, rowIndex: 0, column: 'metadata' })
    ]);
    assert.equal(children[2].messages.findLast((item: any) => item.type === 'detailUpdate').details.column, 'metadata', '连续点击只让最后的选择更新独立详情');
    await disposePanel();
    assert.equal(children[2].closed, true, '关闭主数据库必须关闭独立详情');
    // 再次打开同库，验证此前窗口没有留下占用连接和过时的子窗口。
    await provider.resolveCustomEditor(document, panel);
    await receive({ id: 15, type: 'detachDetails', viewState });
    const verification = new DatabaseSync(databasePath, { readOnly: true });
    try { assert.equal(verification.prepare('SELECT COUNT(*) AS n FROM checkpoints').get()!.n, 1); }
    finally { verification.close(); }
    // 停用扩展时面板可能仍然打开；停用完成后不能再接受数据库请求。
    assert.equal(typeof extension.deactivate, 'function', '扩展应提供可等待的停用入口');
    await extension.deactivate();
    assert.equal(children[3].closed, true, '扩展停用也必须关闭独立详情');
    await receive({ id: 6, type: 'tables' });
    assert.equal(responses.find(item => item.id === 6).ok, false);
    assert.match(responses.find(item => item.id === 6).error, /关闭/);
  } finally {
    await disposePanel();
    for (const entry of disposables) await entry.dispose();
    moduleLoader._load = originalLoad;
    // 仅清理本测试自己创建的临时目录，避免留下测试聊天数据。
    rmSync(temporary, { recursive: true, force: true });
  }
});
