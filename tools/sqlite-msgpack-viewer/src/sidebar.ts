import * as vscode from 'vscode';
import { normalizeRules, setColumnRule } from './configuration';
import type { DecoderName, DecoderRule } from './types';

interface SettingsScope { target: vscode.ConfigurationTarget; }
interface RuleSelection { scope: SettingsScope; rules: DecoderRule[]; index: number; }
type ItemKind = 'action' | 'rules' | 'rule' | 'message' | 'defaultEditor' | 'contextMenu';

class SidebarItem extends vscode.TreeItem {
  constructor(label: string, readonly kind: ItemKind, readonly selection?: RuleSelection, readonly scope?: SettingsScope) {
    super(label, kind === 'rules' ? vscode.TreeItemCollapsibleState.Expanded : vscode.TreeItemCollapsibleState.None);
  }
}

function errorText(error: unknown): string { return error instanceof Error ? error.message : String(error); }
function ruleLabel(rule: DecoderRule): string { return `${rule.database} › ${rule.table} › ${rule.column}`; }
function decoderLabel(rule: DecoderRule): string { return rule.decoder === 'auto' ? `auto（类型列：${rule.typeColumn ?? 'type'}）` : rule.decoder; }

/** 配置树不打开数据库，只读取 VS Code 配置；所有持久化操作都由明确的菜单命令触发。 */
class SettingsSidebar implements vscode.TreeDataProvider<SidebarItem>, vscode.Disposable {
  private readonly changed = new vscode.EventEmitter<SidebarItem | undefined | void>();
  readonly onDidChangeTreeData = this.changed.event;
  private disposed = false;
  private scope: SettingsScope;
  private openingUpdates: Promise<void> = Promise.resolve();

  constructor() {
    const folders = vscode.workspace.workspaceFolders ?? [];
    // editorAssociations 属于 window 设置，统一提供用户/工作区两层，不能写 WorkspaceFolder。
    this.scope = { target: folders.length || vscode.workspace.workspaceFile ? vscode.ConfigurationTarget.Workspace : vscode.ConfigurationTarget.Global };
  }

  dispose(): void { this.disposed = true; this.changed.dispose(); }
  refresh(): void { if (!this.disposed) this.changed.fire(); }
  getTreeItem(item: SidebarItem): vscode.TreeItem { return item; }

  private scopeLabel(scope = this.scope): string {
    if (scope.target === vscode.ConfigurationTarget.Global) return '用户';
    return `工作区${vscode.workspace.workspaceFolders?.length || vscode.workspace.workspaceFile ? '' : '（已关闭）'}`;
  }

  private action(label: string, command: string, icon: string): SidebarItem {
    const item = new SidebarItem(label, 'action');
    item.command = { title: label, command };
    item.iconPath = new vscode.ThemeIcon(icon);
    return item;
  }

  getChildren(parent?: SidebarItem): SidebarItem[] {
    if (!parent) {
      const rules = new SidebarItem('列解码规则（首条匹配优先）', 'rules');
      rules.iconPath = new vscode.ThemeIcon('list-ordered');
      // 侧栏统一编辑用户/工作区设置；提示资源级覆盖，避免用户误以为列表就是每个数据库的最终规则。
      const overriddenFolders = (vscode.workspace.workspaceFolders ?? []).filter(folder =>
        vscode.workspace.getConfiguration('sqliteMsgpack', folder.uri).inspect('columnDecoders')?.workspaceFolderValue !== undefined
      ).map(folder => folder.name);
      rules.tooltip = '显示和编辑当前用户或工作区范围及其继承的规则，添加或编辑的规则放到最前面。文件夹级规则可能覆盖此列表，可在对应数据库的列头修改。';
      if (overriddenFolders.length) {
        rules.description = '有文件夹覆盖';
        rules.tooltip += `\n已有文件夹级规则：${overriddenFolders.join('、')}`;
      }
      return [
        this.action('打开数据库', 'sqliteMsgpack.open', 'database'),
        this.action(`设置范围：${this.scopeLabel()}`, 'sqliteMsgpack.selectSettingsScope', 'settings'),
        this.openingCheckbox('defaultEditor'),
        this.openingCheckbox('contextMenu'),
        rules,
        this.action('添加解码规则', 'sqliteMsgpack.addColumnDecoder', 'add'),
        this.action('打开插件设置', 'sqliteMsgpack.openSettings', 'settings-gear')
      ];
    }
    if (parent.kind !== 'rules') return [];
    try {
      this.assertScope(this.scope);
      const rules = this.readRules(this.scope);
      if (!rules.length) return [new SidebarItem('暂无解码规则', 'message')];
      return rules.map((rule, index) => {
        const item = new SidebarItem(`${index + 1}. ${ruleLabel(rule)}`, 'rule', { scope: this.scope, rules, index });
        item.description = decoderLabel(rule);
        item.tooltip = `数据库：${rule.database}\n表：${rule.table}\n列：${rule.column}\n解码器：${decoderLabel(rule)}\n设置范围：${this.scopeLabel()}\n点击编辑；右键删除。`;
        item.contextValue = 'sqliteMsgpack.columnDecoderRule';
        item.iconPath = new vscode.ThemeIcon('symbol-field');
        item.command = { title: '编辑解码规则', command: 'sqliteMsgpack.editColumnDecoder', arguments: [item] };
        return item;
      });
    } catch (error) {
      const item = this.action(`配置错误：${errorText(error)}`, 'sqliteMsgpack.openSettings', 'warning');
      item.tooltip = '打开插件设置修正配置；也可先切换设置范围。';
      return [item];
    }
  }

  /** 范围只在用户选择时切换；工作区关闭后禁止把旧操作静默写到用户设置。 */
  private assertScope(scope: SettingsScope): void {
    if (this.disposed) throw new Error('插件设置已关闭，请重新打开后操作。');
    if (scope.target !== this.scope.target) throw new Error('设置范围已变化，请重新操作。');
    const folders = vscode.workspace.workspaceFolders ?? [];
    if (scope.target === vscode.ConfigurationTarget.Workspace && !folders.length && !vscode.workspace.workspaceFile) {
      throw new Error('当前工作区已关闭，请重新选择设置范围。');
    }
  }

  private readRules(scope: SettingsScope): DecoderRule[] {
    const values = vscode.workspace.getConfiguration('sqliteMsgpack').inspect<unknown>('columnDecoders');
    // inspect 分层取值可避免在编辑“用户”设置时误带入工作区或文件夹的覆盖规则。
    let value = values?.globalValue !== undefined ? values.globalValue : values?.defaultValue ?? [];
    if (scope.target === vscode.ConfigurationTarget.Workspace && values?.workspaceValue !== undefined) value = values.workspaceValue;
    return normalizeRules(value);
  }

  async selectScope(): Promise<void> {
    const folders = vscode.workspace.workspaceFolders ?? [];
    const choices: (vscode.QuickPickItem & { scope: SettingsScope })[] = [{ label: '用户', description: '所有工作区', scope: { target: vscode.ConfigurationTarget.Global } }];
    if (folders.length || vscode.workspace.workspaceFile) choices.push({ label: '工作区', description: '当前工作区', scope: { target: vscode.ConfigurationTarget.Workspace } });
    const picked = await vscode.window.showQuickPick(choices, { title: '选择插件设置范围', placeHolder: `当前：${this.scopeLabel()}` });
    if (!picked || this.disposed) return;
    this.scope = picked.scope;
    this.refresh();
  }

  async setDefaultEditor(): Promise<void> {
    const scope = this.scope;
    await this.enqueueOpening(() => this.updateDefaultEditor(scope, true));
    // 纯提示不等待关闭；否则命令完成和后续配置操作都会被通知条阻塞。
    void vscode.window.showInformationMessage(`已在${this.scopeLabel(scope)}设置 *.db 关联：SQLite MessagePack Viewer。`);
  }

  /** 连续点击产生独立事件；跨事件串行提交后，下一次操作才能基于已落地的最新配置计算。 */
  private enqueueOpening(action: () => Promise<void>): Promise<void> {
    const result = this.openingUpdates.then(action);
    // 调用方仍接收本次错误，但失败不能阻塞后面的用户操作；执行时再检查范围和停用状态。
    this.openingUpdates = result.catch(() => {});
    return result;
  }

  private associationObject(value: unknown): Record<string, unknown> {
    if (value === undefined) return {};
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('editorAssociations 配置无效，请先在 VS Code 设置中修正。');
    return value as Record<string, unknown>;
  }

  private effectiveDefaultEditor(scope: SettingsScope): unknown {
    const values = vscode.workspace.getConfiguration('workbench').inspect<unknown>('editorAssociations');
    // 对象设置按键继承；工作区另有 *.txt 不应掩盖用户层的 *.db。
    const effective = { ...this.associationObject(values?.defaultValue), ...this.associationObject(values?.globalValue),
      ...(scope.target === vscode.ConfigurationTarget.Workspace ? this.associationObject(values?.workspaceValue) : {}) };
    return effective['*.db'];
  }

  private effectiveContextMenu(scope: SettingsScope): boolean {
    const values = vscode.workspace.getConfiguration('sqliteMsgpack').inspect<boolean>('showContextMenu');
    const global = values?.globalValue ?? values?.defaultValue ?? true;
    return scope.target === vscode.ConfigurationTarget.Workspace ? values?.workspaceValue ?? global : global;
  }

  private openingCheckbox(kind: 'defaultEditor' | 'contextMenu'): SidebarItem {
    const item = new SidebarItem(kind === 'defaultEditor' ? '双击 .db 时使用本插件打开' : '右键菜单中显示“用 MessagePack 查看器打开数据库”', kind, undefined, this.scope);
    item.contextValue = kind === 'defaultEditor' ? 'sqliteMsgpack.openWithDefault' : 'sqliteMsgpack.openWithContextMenu';
    item.tooltip = `设置范围：${this.scopeLabel()}。两个打开方式可同时选择。状态包含此范围继承的上级设置。`;
    try {
      const checked = kind === 'defaultEditor' ? this.effectiveDefaultEditor(this.scope) === 'sqliteMsgpack.viewer' : this.effectiveContextMenu(this.scope);
      item.checkboxState = checked ? vscode.TreeItemCheckboxState.Checked : vscode.TreeItemCheckboxState.Unchecked;
    } catch (error) {
      item.description = '配置错误';
      item.tooltip = errorText(error);
      item.iconPath = new vscode.ThemeIcon('warning');
      item.command = { title: '修正设置', command: 'sqliteMsgpack.openSettings' };
    }
    return item;
  }

  private async updateDefaultEditor(scope: SettingsScope, enabled: boolean): Promise<void> {
    this.assertScope(scope);
    const configuration = vscode.workspace.getConfiguration('workbench');
    const values = configuration.inspect<unknown>('editorAssociations');
    const previous = this.associationObject(scope.target === vscode.ConfigurationTarget.Global ? values?.globalValue : values?.workspaceValue);
    // 只合并选中范围自身的关联，保留其他后缀；取消时也不能删除其他编辑器的关联。
    if (enabled) {
      await configuration.update('editorAssociations', { ...previous, '*.db': 'sqliteMsgpack.viewer' }, scope.target);
      return;
    }
    if (previous['*.db'] === 'sqliteMsgpack.viewer') {
      const remaining = { ...previous };
      delete remaining['*.db'];
      await configuration.update('editorAssociations', remaining, scope.target);
    }
    if (this.effectiveDefaultEditor(scope) === 'sqliteMsgpack.viewer') {
      void vscode.window.showInformationMessage('此范围仍继承上级的 .db 打开关联，复选框保持勾选；请切换到用户范围取消相应关联。');
    }
  }

  async toggleOpening(item: SidebarItem, state: vscode.TreeItemCheckboxState): Promise<void> {
    if (!item.scope) return;
    const scope = item.scope;
    const enabled = state === vscode.TreeItemCheckboxState.Checked;
    await this.enqueueOpening(async () => {
      this.assertScope(scope);
      if (item.kind === 'defaultEditor') await this.updateDefaultEditor(scope, enabled);
      else if (item.kind === 'contextMenu') await vscode.workspace.getConfiguration('sqliteMsgpack').update('showContextMenu', enabled, scope.target);
    });
  }

  private async promptRule(existing?: DecoderRule): Promise<DecoderRule | undefined> {
    const prompt = async (title: string, value: string, placeHolder?: string) => vscode.window.showInputBox({
      title, value, placeHolder, ignoreFocusOut: true,
      validateInput: input => !input.length || input.length > 2048 ? '请输入 1–2048 个字符。' : undefined
    });
    const database = await prompt('解码规则 1/4：数据库文件名或路径', existing?.database ?? '*', '例如 example.db 或 **/data/*.db');
    if (database === undefined) return;
    // 只有数据库路径支持 glob；表名和列名必须按现有解码器的精确匹配规则填写。
    const table = await prompt('解码规则 2/4：表名', existing?.table ?? '', '填写准确的数据库表名');
    if (table === undefined) return;
    const column = await prompt('解码规则 3/4：列名', existing?.column ?? '', '填写准确的列名');
    if (column === undefined) return;
    const choices: (vscode.QuickPickItem & { decoder: DecoderName })[] = [
      { label: 'none', decoder: 'none', description: '保留原始显示' },
      { label: 'msgpack', decoder: 'msgpack', description: 'MessagePack' },
      { label: 'langgraph', decoder: 'langgraph', description: 'LangGraph checkpoints' },
      { label: 'json', decoder: 'json', description: 'JSON' },
      { label: 'auto', decoder: 'auto', description: '按同行的类型列选择解码器' }
    ];
    if (existing) choices.sort((a, b) => Number(b.decoder === existing.decoder) - Number(a.decoder === existing.decoder));
    const picked = await vscode.window.showQuickPick(choices, { title: '解码规则 4/4：解码器', placeHolder: existing ? `当前：${decoderLabel(existing)}` : '选择解码方式', ignoreFocusOut: true });
    if (!picked) return;
    let typeColumn: string | undefined;
    if (picked.decoder === 'auto') {
      typeColumn = await prompt('auto：同行类型列名称', existing?.typeColumn ?? 'type');
      if (typeColumn === undefined) return;
    }
    return normalizeRules([{ database, table, column, decoder: picked.decoder, ...(typeColumn === undefined ? {} : { typeColumn }) }])[0];
  }

  private async chooseRule(item?: SidebarItem): Promise<RuleSelection | undefined> {
    if (item?.kind === 'rule' && item.selection) return item.selection;
    const scope = this.scope;
    this.assertScope(scope);
    const rules = this.readRules(scope);
    if (!rules.length) { void vscode.window.showInformationMessage('当前设置范围没有解码规则。'); return; }
    const picked = await vscode.window.showQuickPick(rules.map((rule, index) => ({ label: `${index + 1}. ${ruleLabel(rule)}`, description: decoderLabel(rule), index })), { title: '选择解码规则' });
    return picked ? { scope, rules, index: picked.index } : undefined;
  }

  /** 菜单开启后配置仍可被其他窗口修改；用完整快照核对，避免相同索引指向另一条规则。 */
  private latestForSelection(selection: RuleSelection): DecoderRule[] {
    this.assertScope(selection.scope);
    const latest = this.readRules(selection.scope);
    if (!latest[selection.index] || JSON.stringify(latest) !== JSON.stringify(selection.rules)) {
      throw new Error('解码规则已变化，请重新选择后操作。');
    }
    return latest;
  }

  async addRule(): Promise<void> {
    const scope = this.scope;
    this.assertScope(scope);
    const rule = await this.promptRule();
    if (!rule) return;
    this.assertScope(scope);
    // 提示框期间新增的其他规则也应保留，所以完成输入后才重新读取配置。
    const rules = setColumnRule(this.readRules(scope), rule);
    await vscode.workspace.getConfiguration('sqliteMsgpack').update('columnDecoders', rules, scope.target);
  }

  async editRule(item?: SidebarItem): Promise<void> {
    const selection = await this.chooseRule(item);
    if (!selection) return;
    const current = this.latestForSelection(selection)[selection.index];
    const rule = await this.promptRule(current);
    if (!rule) return;
    const rules = this.latestForSelection(selection).filter((_rule, index) => index !== selection.index);
    const { scope } = selection;
    await vscode.workspace.getConfiguration('sqliteMsgpack').update('columnDecoders', setColumnRule(rules, rule), scope.target);
  }

  async deleteRule(item?: SidebarItem): Promise<void> {
    const selection = await this.chooseRule(item);
    if (!selection) return;
    const rule = this.latestForSelection(selection)[selection.index];
    const picked = await vscode.window.showQuickPick([
      { label: '取消', remove: false }, { label: '删除规则', description: ruleLabel(rule), remove: true }
    ], { title: '确认删除解码规则', placeHolder: `${decoderLabel(rule)} · ${this.scopeLabel(selection.scope)}` });
    if (!picked?.remove) return;
    const rules = this.latestForSelection(selection).filter((_rule, index) => index !== selection.index);
    const { scope } = selection;
    await vscode.workspace.getConfiguration('sqliteMsgpack').update('columnDecoders', rules, scope.target);
  }
}

/** 注册资源统一交给扩展上下文释放，停用后不留下树监听或命令。 */
export function registerSidebar(context: vscode.ExtensionContext): void {
  const sidebar = new SettingsSidebar();
  const view = vscode.window.createTreeView('sqliteMsgpack.settings', { treeDataProvider: sidebar, manageCheckboxStateManually: true });
  const command = (name: string, action: (item?: SidebarItem) => Thenable<unknown> | Promise<unknown>) => vscode.commands.registerCommand(name, async (item?: SidebarItem) => {
    try { await action(item); }
    catch (error) { void vscode.window.showErrorMessage(errorText(error)); }
    finally { sidebar.refresh(); }
  });
  context.subscriptions.push(
    sidebar,
    view,
    view.onDidChangeCheckboxState(async event => {
      // 手动管理复选框，提交失败或继承仍生效时刷新真实配置，避免显示错误的勾选状态。
      for (const [item, state] of event.items) {
        try { await sidebar.toggleOpening(item, state); }
        catch (error) { void vscode.window.showErrorMessage(errorText(error)); }
      }
      sidebar.refresh();
    }),
    vscode.workspace.onDidChangeConfiguration(event => {
      if (event.affectsConfiguration('sqliteMsgpack.columnDecoders') || event.affectsConfiguration('sqliteMsgpack.showContextMenu') || event.affectsConfiguration('workbench.editorAssociations')) sidebar.refresh();
    }),
    vscode.workspace.onDidChangeWorkspaceFolders(() => sidebar.refresh()),
    command('sqliteMsgpack.selectSettingsScope', () => sidebar.selectScope()),
    command('sqliteMsgpack.setDefaultDbEditor', () => sidebar.setDefaultEditor()),
    command('sqliteMsgpack.addColumnDecoder', () => sidebar.addRule()),
    command('sqliteMsgpack.editColumnDecoder', item => sidebar.editRule(item)),
    command('sqliteMsgpack.deleteColumnDecoder', item => sidebar.deleteRule(item)),
    command('sqliteMsgpack.openSettings', () => vscode.commands.executeCommand('workbench.action.openSettings', '@ext:ameng-local.sqlite-msgpack-viewer'))
  );
}
