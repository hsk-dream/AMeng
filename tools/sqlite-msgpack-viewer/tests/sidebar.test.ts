import assert from 'node:assert/strict';
import { after, before, test } from 'node:test';
import Module from 'node:module';
import type { DecoderRule } from '../src/types';

const originalRule: DecoderRule = { database: 'example.db', table: 'checkpoints', column: 'checkpoint', decoder: 'langgraph' };
type Stored = { defaultValue?: unknown; globalValue?: unknown; workspaceValue?: unknown; workspaceFolderValue?: unknown };
type Response = unknown | ((items: any, options: any) => unknown);
let current: ReturnType<typeof harness>;
let registerSidebar: (context: any) => void;
const loader = Module as unknown as { _load: (name: string, ...args: any[]) => any };
const originalLoad = loader._load;

function disposable(callback = () => {}) { return { dispose: callback }; }
class Emitter {
  private listeners = new Set<(value: any) => void>();
  event = (listener: (value: any) => void) => { this.listeners.add(listener); return disposable(() => this.listeners.delete(listener)); };
  fire(value?: any) { return Promise.all([...this.listeners].map(listener => listener(value))); }
  dispose() { this.listeners.clear(); }
  get size() { return this.listeners.size; }
}
const uri = (name: string) => ({ fsPath: `C:/work/${name}`, toString: () => `file:///C:/work/${name}` });
const folder = (name: string, index = 0) => ({ name, index, uri: uri(name) });

// VS Code 是外部运行时；此替身只模拟配置边界，所有菜单与规则处理仍执行真实实现。
const vscode = {
  EventEmitter: Emitter,
  ThemeIcon: class { constructor(public id: string) {} },
  TreeItem: class { constructor(public label: string, public collapsibleState = 0) {} },
  TreeItemCollapsibleState: { None: 0, Collapsed: 1, Expanded: 2 },
  TreeItemCheckboxState: { Unchecked: 0, Checked: 1 },
  ConfigurationTarget: { Global: 1, Workspace: 2, WorkspaceFolder: 3 },
  workspace: {
    get workspaceFolders() { return current.folders; },
    get workspaceFile() { return current.workspaceFile; },
    getConfiguration: (section: string, resource: any) => ({
      inspect: (key: string) => {
        const stored = current.config[`${section}.${key}`];
        return section === 'sqliteMsgpack' && key === 'columnDecoders' && resource && Object.hasOwn(current.folderRules, resource.toString())
          ? { ...stored, workspaceFolderValue: current.folderRules[resource.toString()] } : stored;
      },
      get: (key: string, fallback: unknown) => {
        const stored = current.config[`${section}.${key}`];
        return stored?.workspaceFolderValue ?? stored?.workspaceValue ?? stored?.globalValue ?? stored?.defaultValue ?? fallback;
      },
      update: async (key: string, value: unknown, target: number) => {
        await current.beforeWrite?.();
        if (current.writeError) throw current.writeError;
        current.writes.push({ section, key, value, target, resource });
        const stored = current.config[`${section}.${key}`] ??= {};
        const field = target === 1 ? 'globalValue' : target === 2 ? 'workspaceValue' : 'workspaceFolderValue';
        stored[field] = value;
      }
    }),
    onDidChangeConfiguration: (fn: any) => current.configurationChanged.event(fn),
    onDidChangeWorkspaceFolders: (fn: any) => current.foldersChanged.event(fn)
  },
  window: {
    createTreeView: (id: string, options: any) => {
      const owner = current;
      current.view = { id, provider: options.treeDataProvider, manageCheckboxStateManually: options.manageCheckboxStateManually };
      return { onDidChangeCheckboxState: owner.checkboxChanged.event, dispose() { owner.viewDisposed = true; } };
    },
    showInputBox: async (options: any) => current.respond(current.inputs, options, options),
    showQuickPick: async (items: any, options: any) => current.respond(current.picks, items, options),
    showErrorMessage: (message: string) => { current.errors.push(message); return current.messageClosed ?? Promise.resolve(); },
    showInformationMessage: (message: string) => { current.information.push(message); return current.messageClosed ?? Promise.resolve(); }
  },
  commands: {
    registerCommand: (id: string, command: any) => { current.commands.set(id, command); const owner = current; return disposable(() => owner.commands.delete(id)); },
    executeCommand: async (...args: any[]) => { current.executed.push(args); }
  }
};

function harness(folders = [folder('first')]) {
  const instance = {
    folders, workspaceFile: undefined as any,
    config: { 'sqliteMsgpack.columnDecoders': { defaultValue: [originalRule] }, 'sqliteMsgpack.showContextMenu': { defaultValue: true } } as Record<string, Stored>,
    folderRules: {} as Record<string, unknown>,
    writes: [] as any[], writeError: undefined as Error | undefined, beforeWrite: undefined as (() => Promise<void>) | undefined, commands: new Map<string, (...args: any[]) => any>(),
    inputs: [] as Response[], picks: [] as Response[], errors: [] as string[], information: [] as string[], executed: [] as any[],
    messageClosed: undefined as Promise<void> | undefined,
    configurationChanged: new Emitter(), foldersChanged: new Emitter(), checkboxChanged: new Emitter(), view: undefined as any, viewDisposed: false,
    subscriptions: [] as { dispose(): void }[],
    respond(queue: Response[], items: any, options: any) { const response = queue.shift(); return typeof response === 'function' ? response(items, options) : response; },
    async command(name: string, ...args: any[]) { assert.ok(instance.commands.has(name), `缺少命令 ${name}`); await instance.commands.get(name)!(...args); },
    async roots() { return instance.view.provider.getChildren(); },
    async rules() { const root = (await instance.roots()).find((item: any) => item.collapsibleState); return instance.view.provider.getChildren(root); },
    async toggle(kind: string, state: number) { const item = (await instance.roots()).find((entry: any) => entry.contextValue === kind); assert.ok(item, `缺少复选框 ${kind}`); await instance.checkboxChanged.fire({ items: [[item, state]] }); },
    dispose() { for (const item of instance.subscriptions) item.dispose(); }
  };
  current = instance;
  return instance;
}

before(async () => {
  loader._load = function(name, ...args) { return name === 'vscode' ? vscode : originalLoad.call(this, name, ...args); };
  ({ registerSidebar } = await import('../src/sidebar.js'));
});
after(() => { loader._load = originalLoad; });

test('activation offers settings without changing persisted configuration; explicit default association preserves scope entries', async () => {
  const h = harness();
  h.config['workbench.editorAssociations'] = { globalValue: { '*.other': 'global.viewer' }, workspaceValue: { '*.txt': 'text.viewer', '*.db': 'old.viewer' } };
  registerSidebar(h);
  assert.ok(h.view, '激活应创建原生设置树');
  assert.equal(h.writes.length, 0, '打开侧栏不能写设置');
  const roots = await h.roots();
  assert.ok(roots.some((item: any) => item.command?.command === 'sqliteMsgpack.open'));
  await h.command('sqliteMsgpack.setDefaultDbEditor');
  assert.deepEqual(h.writes.map(({ section, key, value, target }: any) => ({ section, key, value, target })), [{
    section: 'workbench', key: 'editorAssociations', value: { '*.txt': 'text.viewer', '*.db': 'sqliteMsgpack.viewer' }, target: 2
  }]);
  assert.equal(h.writes[0].resource, undefined);
  h.dispose();
});

test('scope selection controls inherited rules and writes; multi-root defaults to workspace', async () => {
  const h = harness([folder('one'), folder('two', 1)]);
  h.config['sqliteMsgpack.columnDecoders'] = { defaultValue: [originalRule], globalValue: [{ ...originalRule, decoder: 'json' }], workspaceValue: [{ ...originalRule, decoder: 'msgpack' }], workspaceFolderValue: [{ ...originalRule, decoder: 'none' }] };
  registerSidebar(h);
  await h.command('sqliteMsgpack.setDefaultDbEditor');
  assert.equal(h.writes[0].target, 2);
  assert.equal((await h.rules())[0].description, 'msgpack');
  h.picks.push((items: any[]) => items.find(item => item.label === '用户'));
  await h.command('sqliteMsgpack.selectSettingsScope');
  assert.equal((await h.rules())[0].description, 'json');
  await h.command('sqliteMsgpack.setDefaultDbEditor');
  assert.equal(h.writes[1].target, 1);
  h.picks.push((items: any[]) => { assert.equal(items.length, 2); return items.find(item => item.label === '工作区'); });
  await h.command('sqliteMsgpack.selectSettingsScope');
  await h.command('sqliteMsgpack.setDefaultDbEditor');
  assert.equal(h.writes[2].target, 2);
  h.dispose();
});

test('add rule reads latest configuration after prompts and retains custom auto type column', async () => {
  const h = harness(); registerSidebar(h);
  h.inputs.push('new.db', 'writes', 'value', () => {
    h.config['sqliteMsgpack.columnDecoders'].workspaceValue = [{ ...originalRule, column: 'metadata', decoder: 'json' }];
    return 'codec';
  });
  h.picks.push((items: any[]) => items.find(item => item.label === 'auto'));
  await h.command('sqliteMsgpack.addColumnDecoder');
  assert.deepEqual(h.writes[0].value, [
    { database: 'new.db', table: 'writes', column: 'value', decoder: 'auto', typeColumn: 'codec' },
    { ...originalRule, column: 'metadata', decoder: 'json' }
  ]);
  h.dispose();
});

test('cancelling any rule prompt or scope selection leaves configuration unchanged', async () => {
  for (let cancelledAt = 0; cancelledAt < 5; cancelledAt++) {
    const h = harness(); registerSidebar(h);
    h.inputs.push(...['new.db', 'writes', 'value', 'codec'].map((value, index) => index === cancelledAt ? undefined : value));
    h.picks.push(cancelledAt === 4 ? undefined : (items: any[]) => items.find(item => item.label === 'auto'));
    await h.command('sqliteMsgpack.addColumnDecoder');
    await h.command('sqliteMsgpack.selectSettingsScope');
    assert.deepEqual(h.writes, []);
    h.dispose();
  }
});

test('edit and delete reject a stale rule selection instead of overwriting concurrent changes', async () => {
  const h = harness(); registerSidebar(h);
  const selected = (await h.rules())[0];
  h.inputs.push('example.db', 'checkpoints', 'checkpoint');
  h.picks.push((items: any[]) => {
    h.config['sqliteMsgpack.columnDecoders'].workspaceValue = [{ ...originalRule, decoder: 'json' }];
    return items.find(item => item.label === 'none');
  });
  await h.command('sqliteMsgpack.editColumnDecoder', selected);
  assert.deepEqual(h.writes, []);
  assert.match(h.errors.join('\n'), /变化|更新/);
  await h.command('sqliteMsgpack.deleteColumnDecoder', selected);
  assert.deepEqual(h.writes, []);
  h.dispose();
});

test('editing replaces the selected match at first priority; deleting rechecks after confirmation', async () => {
  const h = harness(); registerSidebar(h);
  h.config['sqliteMsgpack.columnDecoders'].workspaceValue = [{ ...originalRule, database: '*' }, originalRule];
  const selected = (await h.rules())[1];
  h.inputs.push('example.db', 'checkpoints', 'renamed');
  h.picks.push((items: any[]) => items.find(item => item.label === 'json'));
  await h.command('sqliteMsgpack.editColumnDecoder', selected);
  assert.deepEqual(h.writes[0].value, [{ ...originalRule, column: 'renamed', decoder: 'json' }, { ...originalRule, database: '*' }]);
  const updated = (await h.rules())[0];
  h.picks.push((items: any[]) => {
    h.config['sqliteMsgpack.columnDecoders'].workspaceValue = [originalRule];
    return items.find(item => item.label === '删除规则');
  });
  await h.command('sqliteMsgpack.deleteColumnDecoder', updated);
  assert.equal(h.writes.length, 1);
  assert.match(h.errors.join('\n'), /变化|更新/);
  h.dispose();
});

test('invalid rules produce a visible error and never replace malformed configuration', async () => {
  const h = harness(); registerSidebar(h);
  h.config['sqliteMsgpack.columnDecoders'].workspaceValue = [{ ...originalRule, decoder: 'invalid' }];
  assert.match((await h.rules())[0].label, /无效|错误/);
  h.inputs.push('new.db', 'writes', 'value');
  h.picks.push((items: any[]) => items.find(item => item.label === 'json'));
  await h.command('sqliteMsgpack.addColumnDecoder');
  assert.deepEqual(h.writes, []);
  assert.ok(h.errors.length);
  h.dispose();
});

test('configuration and folder changes refresh tree and closed workspace cannot silently redirect writes', async () => {
  const h = harness(); registerSidebar(h);
  let refreshes = 0;
  h.view.provider.onDidChangeTreeData(() => { refreshes++; });
  h.configurationChanged.fire({ affectsConfiguration: (key: string) => key === 'sqliteMsgpack.columnDecoders' });
  h.folders = [];
  h.foldersChanged.fire({ added: [], removed: [folder('first')] });
  assert.equal(refreshes, 2);
  await h.command('sqliteMsgpack.setDefaultDbEditor');
  assert.deepEqual(h.writes, []);
  assert.match(h.errors.join('\n'), /范围|工作区/);
  await h.command('sqliteMsgpack.openSettings');
  assert.deepEqual(h.executed, [['workbench.action.openSettings', '@ext:ameng-local.sqlite-msgpack-viewer']]);
  h.dispose();
  assert.equal(h.configurationChanged.size, 0);
  assert.equal(h.foldersChanged.size, 0);
  assert.equal(h.commands.size, 0);
  assert.equal(h.viewDisposed, true);
  assert.equal(h.checkboxChanged.size, 0);
});

test('opening methods are independent checkboxes and toggling one preserves the other setting', async () => {
  const h = harness(); registerSidebar(h);
  h.config['workbench.editorAssociations'] = { workspaceValue: { '*.txt': 'text.viewer' } };
  assert.equal(h.view.manageCheckboxStateManually, true);
  await h.toggle('sqliteMsgpack.openWithDefault', 1);
  assert.deepEqual(h.config['workbench.editorAssociations'].workspaceValue, { '*.txt': 'text.viewer', '*.db': 'sqliteMsgpack.viewer' });
  assert.equal(h.config['sqliteMsgpack.showContextMenu'].workspaceValue, undefined);
  await h.toggle('sqliteMsgpack.openWithContextMenu', 0);
  assert.equal(h.config['sqliteMsgpack.showContextMenu'].workspaceValue, false);
  assert.deepEqual(h.config['workbench.editorAssociations'].workspaceValue, { '*.txt': 'text.viewer', '*.db': 'sqliteMsgpack.viewer' });
  await h.toggle('sqliteMsgpack.openWithDefault', 0);
  assert.deepEqual(h.config['workbench.editorAssociations'].workspaceValue, { '*.txt': 'text.viewer' });
  assert.equal(h.config['sqliteMsgpack.showContextMenu'].workspaceValue, false);
  assert.ok(h.writes.every(write => write.target === 2));
  h.dispose();
});

test('clearing a local association preserves inherited and unrelated editor associations without false unchecked state', async () => {
  const h = harness(); registerSidebar(h);
  h.config['workbench.editorAssociations'] = { globalValue: { '*.db': 'sqliteMsgpack.viewer' }, workspaceValue: { '*.db': 'sqliteMsgpack.viewer', '*.txt': 'text.viewer' } };
  await h.toggle('sqliteMsgpack.openWithDefault', 0);
  assert.deepEqual(h.config['workbench.editorAssociations'].workspaceValue, { '*.txt': 'text.viewer' });
  assert.equal((await h.roots()).find((item: any) => item.contextValue === 'sqliteMsgpack.openWithDefault').checkboxState, 1);
  assert.match(h.information.join('\n'), /继承|用户/);
  await h.toggle('sqliteMsgpack.openWithDefault', 0);
  assert.equal(h.writes.length, 1, '继承关联不能通过删除不存在的本层值来伪装关闭');
  h.config['workbench.editorAssociations'].workspaceValue = { '*.db': 'someone.else', '*.txt': 'text.viewer' };
  await h.toggle('sqliteMsgpack.openWithDefault', 0);
  assert.equal(h.writes.length, 1, '不能移除其他编辑器拥有的关联');
  h.dispose();
});

test('malformed null rules are reported instead of falling back and silently replacing user data', async () => {
  const h = harness(); registerSidebar(h);
  h.config['sqliteMsgpack.columnDecoders'].workspaceValue = null;
  assert.match((await h.rules())[0].label, /错误|规则/);
  h.inputs.push('new.db', 'writes', 'value');
  h.picks.push((items: any[]) => items.find(item => item.label === 'json'));
  await h.command('sqliteMsgpack.addColumnDecoder');
  assert.deepEqual(h.writes, []);
  h.dispose();
});

test('delete requires confirmation and removes only the selected rule at the chosen scope', async () => {
  const h = harness(); registerSidebar(h);
  const metadata = { ...originalRule, column: 'metadata', decoder: 'json' };
  h.config['sqliteMsgpack.columnDecoders'].workspaceValue = [originalRule, metadata];
  const selected = (await h.rules())[1];
  await h.command('sqliteMsgpack.deleteColumnDecoder', selected);
  assert.equal(h.writes.length, 0);
  h.picks.push((items: any[]) => items.find(item => item.label === '删除规则'));
  await h.command('sqliteMsgpack.deleteColumnDecoder', selected);
  assert.deepEqual(h.writes.map(({ key, value, target }: any) => ({ key, value, target })), [{ key: 'columnDecoders', value: [originalRule], target: 2 }]);
  h.dispose();
});

test('a checkbox write failure refreshes the real state and leaves both opening methods unchanged', async () => {
  const h = harness(); registerSidebar(h);
  let refreshes = 0;
  h.view.provider.onDidChangeTreeData(() => { refreshes++; });
  h.writeError = new Error('设置文件不可写');
  await h.toggle('sqliteMsgpack.openWithContextMenu', 0);
  await h.toggle('sqliteMsgpack.openWithDefault', 1);
  const items = await h.roots();
  assert.equal(items.find((item: any) => item.contextValue === 'sqliteMsgpack.openWithDefault').checkboxState, 0);
  assert.equal(items.find((item: any) => item.contextValue === 'sqliteMsgpack.openWithContextMenu').checkboxState, 1);
  assert.equal(h.writes.length, 0);
  assert.equal(refreshes, 2);
  assert.equal(h.errors.length, 2);
  h.dispose();
});

test('changing scope while adding a rule aborts instead of writing to an unexpected scope', async () => {
  const h = harness(); registerSidebar(h);
  h.inputs.push('new.db', 'writes', 'value');
  h.picks.push(async (items: any[]) => {
    h.picks.push((scopes: any[]) => scopes.find(item => item.label === '用户'));
    await h.command('sqliteMsgpack.selectSettingsScope');
    return items.find(item => item.label === 'json');
  });
  await h.command('sqliteMsgpack.addColumnDecoder');
  assert.equal(h.writes.length, 0);
  assert.match(h.errors.join('\n'), /范围已变化/);
  h.dispose();
});

test('an empty window defaults to user settings and both opening choices can remain checked', async () => {
  const h = harness([]); registerSidebar(h);
  await h.toggle('sqliteMsgpack.openWithDefault', 1);
  await h.toggle('sqliteMsgpack.openWithContextMenu', 1);
  assert.ok(h.writes.every(write => write.target === 1));
  const opening = (await h.roots()).filter((item: any) => item.checkboxState !== undefined);
  assert.equal(opening.length, 2);
  assert.ok(opening.every((item: any) => item.checkboxState === 1));
  h.dispose();
});

test('new rules require explicit table and column names instead of offering unsupported wildcard defaults', async () => {
  const h = harness(); registerSidebar(h);
  h.inputs.push('example.db', (options: any) => {
    assert.equal(options.value, '');
    assert.ok(options.validateInput(''), '空表名必须要求用户填写');
    assert.doesNotMatch(options.placeHolder, /通配符|\*/);
    return 'checkpoints';
  }, (options: any) => {
    assert.equal(options.value, '');
    assert.ok(options.validateInput(''), '空列名必须要求用户填写');
    assert.doesNotMatch(options.placeHolder, /通配符|\*/);
    return 'checkpoint';
  });
  h.picks.push((items: any[]) => items.find(item => item.label === 'json'));
  await h.command('sqliteMsgpack.addColumnDecoder');
  assert.deepEqual(h.errors, []);
  assert.deepEqual(h.writes[0].value, [{ ...originalRule, decoder: 'json' }]);
  h.dispose();
});

test('rule list identifies folder overrides without mixing those rules into workspace edits', async () => {
  const h = harness([folder('one'), folder('two', 1)]); registerSidebar(h);
  h.folderRules['file:///C:/work/two'] = [{ ...originalRule, decoder: 'none' }];
  const group = (await h.roots()).find((item: any) => item.collapsibleState);
  assert.equal(group.description, '有文件夹覆盖');
  assert.match(group.tooltip, /two/);
  assert.match(group.tooltip, /列头/);
  assert.equal((await h.rules())[0].description, 'langgraph');
  h.inputs.push('new.db', 'writes', 'value');
  h.picks.push((items: any[]) => items.find(item => item.label === 'json'));
  await h.command('sqliteMsgpack.addColumnDecoder');
  assert.deepEqual(h.writes[0].value, [{ database: 'new.db', table: 'writes', column: 'value', decoder: 'json' }, originalRule]);
  assert.deepEqual(h.folderRules['file:///C:/work/two'], [{ ...originalRule, decoder: 'none' }]);
  h.dispose();
});

test('rapid check then uncheck waits for the first write and preserves the latest user choice', async () => {
  const h = harness(); registerSidebar(h);
  h.config['workbench.editorAssociations'] = { workspaceValue: { '*.txt': 'text.viewer' } };
  let release!: () => void;
  let firstStarted!: () => void;
  const blocked = new Promise<void>(resolve => { release = resolve; });
  const started = new Promise<void>(resolve => { firstStarted = resolve; });
  let first = true;
  h.beforeWrite = async () => { if (first) { first = false; firstStarted(); await blocked; } };
  const checking = h.toggle('sqliteMsgpack.openWithDefault', 1);
  await started;
  const unchecking = h.toggle('sqliteMsgpack.openWithDefault', 0);
  // 让第二次事件先进入处理；此时首次异步 update 尚未将关联落地。
  await new Promise<void>(resolve => setImmediate(resolve));
  release();
  await Promise.all([checking, unchecking]);
  assert.deepEqual(h.config['workbench.editorAssociations'].workspaceValue, { '*.txt': 'text.viewer' });
  assert.equal((await h.roots()).find((item: any) => item.contextValue === 'sqliteMsgpack.openWithDefault').checkboxState, 0);
  h.dispose();
});

test('configuration commands finish without waiting for informational or error notifications to close', async () => {
  const h = harness(); registerSidebar(h);
  h.messageClosed = new Promise<void>(() => {});
  const finishesPromptly = (promise: Promise<void>) => Promise.race([
    promise.then(() => true), new Promise<boolean>(resolve => setImmediate(() => resolve(false)))
  ]);
  assert.equal(await finishesPromptly(h.command('sqliteMsgpack.setDefaultDbEditor')), true);
  h.writeError = new Error('设置文件暂不可写');
  assert.equal(await finishesPromptly(h.toggle('sqliteMsgpack.openWithContextMenu', 0)), true);
  h.writeError = undefined;
  assert.equal(await finishesPromptly(h.toggle('sqliteMsgpack.openWithContextMenu', 0)), true, '失败提示不应阻塞后续保存');
  assert.equal(h.config['sqliteMsgpack.showContextMenu'].workspaceValue, false);
  h.dispose();
});
