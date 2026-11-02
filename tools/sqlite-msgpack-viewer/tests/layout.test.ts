import assert from 'node:assert/strict';
import { test } from 'node:test';
import * as ui from '../src/webview.js';

// 只模拟 DOM 与 VS Code 状态边界，拖动计算、约束和持久化使用生产实现。
class Target {
  listeners = new Map<string, Set<(event: any) => void>>();
  addEventListener(type: string, fn: (event: any) => void) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(fn);
  }
  removeEventListener(type: string, fn: (event: any) => void) { this.listeners.get(type)?.delete(fn); }
  emit(type: string, fields: Record<string, any> = {}) {
    const event = { button: 0, pointerId: 1, clientX: 0, preventDefault() {}, stopPropagation() {}, ...fields };
    for (const fn of [...(this.listeners.get(type) ?? [])]) fn(event);
  }
}
class Node extends Target {
  children: Node[] = [];
  className = '';
  tabIndex = 0;
  title = '';
  textContent = '';
  attributes: Record<string, string> = {};
  captured = new Set<number>();
  style: any = { setProperty(name: string, value: string) { this[name] = value; }, getPropertyValue(name: string) { return this[name] ?? ''; } };
  classList = { add: (_name: string) => {}, remove: (_name: string) => {} };
  constructor(public tagName: string, public width = 1006) { super(); }
  setAttribute(name: string, value: string) { this.attributes[name] = value; }
  appendChild(node: Node) { this.children.push(node); return node; }
  insertBefore(node: Node, next: Node | null) { this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, node); return node; }
  get firstChild() { return this.children[0] ?? null; }
  getBoundingClientRect() { return { left: 0, width: this.width }; }
  setPointerCapture(id: number) { this.captured.add(id); }
  hasPointerCapture(id: number) { return this.captured.has(id); }
  releasePointerCapture(id: number) { this.captured.delete(id); }
}
function harness(initialState?: any) {
  const nodes = new Map([['workspace', new Node('main')], ['pane-splitter', new Node('div')]]);
  const document = { body: new Node('body'), getElementById: (id: string) => nodes.get(id), createElement: (tag: string) => new Node(tag) };
  const window = Object.assign(new Target(), { innerWidth: 1200 });
  let state = initialState;
  const create = (ui as any).createViewerLayout;
  assert.equal(typeof create, 'function', 'viewer must expose its resizable layout controller');
  const layout = create(document, { getState: () => state, setState: (value: any) => { state = value; } }, window);
  layout.setDatabase('E:/synthetic.db');
  const mount = (tableName = 'checkpoints') => {
    const table = new Node('table');
    const headers = [new Node('th'), new Node('th')];
    layout.bindColumns(table, headers, tableName, [{ name: 'checkpoint', type: 'BLOB' }, { name: 'metadata', type: 'TEXT' }]);
    return { table, headers, handles: headers.map(header => header.children.find(node => node.className === 'column-resize-handle')!), columns: table.children[0].children };
  };
  return { layout, nodes, window, mount, state: () => state };
}

test('dragging a column changes only that width and clamps both bounds', () => {
  const h = harness(); const grid = h.mount();
  assert.equal(grid.columns[1].style.width, '320px');
  grid.handles[0].emit('pointerdown', { clientX: 200 });
  h.window.emit('pointermove', { clientX: 320 });
  h.window.emit('pointerup', { clientX: 320 });
  assert.equal(grid.columns[1].style.width, '440px');
  assert.equal(grid.columns[2].style.width, '220px');
  assert.equal(grid.table.style.width, '708px');
  grid.handles[0].emit('pointerdown', { clientX: 200 });
  h.window.emit('pointermove', { clientX: -900 });
  h.window.emit('pointerup');
  assert.equal(grid.columns[1].style.width, '96px');
  grid.handles[0].emit('pointerdown');
  h.window.emit('pointermove', { clientX: 4000 });
  h.window.emit('pointerup');
  assert.equal(grid.columns[1].style.width, '1600px');
});

test('column widths survive redraws and remain isolated by table and database', () => {
  const h = harness(); const first = h.mount();
  first.handles[0].emit('keydown', { key: 'ArrowRight' });
  assert.equal(h.mount().columns[1].style.width, '336px');
  assert.equal(h.mount('writes').columns[1].style.width, '320px');
  assert.equal(h.mount().columns[1].style.width, '336px');
  const restored = harness(h.state());
  assert.equal(restored.mount().columns[1].style.width, '336px');
  restored.layout.setDatabase('E:/other.db');
  assert.equal(restored.mount().columns[1].style.width, '320px');
});

test('pane dragging respects minimum pane widths and supports keyboard and reset', () => {
  const h = harness(); const splitter = h.nodes.get('pane-splitter')!;
  splitter.emit('pointerdown', { clientX: 540 });
  h.window.emit('pointermove', { clientX: 10000 });
  h.window.emit('pointerup');
  assert.equal(splitter.attributes['aria-valuenow'], '76');
  splitter.emit('keydown', { key: 'ArrowLeft' });
  assert.equal(splitter.attributes['aria-valuenow'], '74');
  splitter.emit('dblclick');
  assert.equal(splitter.attributes['aria-valuenow'], '54');
  const restored = harness(h.state());
  assert.equal(restored.nodes.get('pane-splitter')!.attributes['aria-valuenow'], '54');
});

test('cancel, blur and column redraw remove drag listeners and pointer capture', () => {
  const h = harness(); const grid = h.mount();
  grid.handles[0].emit('pointerdown');
  h.window.emit('pointermove', { clientX: 40 });
  h.window.emit('pointercancel');
  assert.equal(grid.handles[0].captured.size, 0);
  h.window.emit('pointermove', { clientX: 200 });
  assert.equal(grid.columns[1].style.width, '360px');
  grid.handles[0].emit('pointerdown'); h.window.emit('blur');
  assert.equal(grid.handles[0].captured.size, 0);
  grid.handles[0].emit('pointerdown'); h.layout.clearColumns();
  assert.equal(grid.handles[0].captured.size, 0);
  assert.equal(h.window.listeners.get('pointermove')?.size ?? 0, 0);
});

test('narrow layout disables the vertical separator and restores saved ratio when widened', () => {
  const h = harness(); const splitter = h.nodes.get('pane-splitter')!;
  splitter.emit('keydown', { key: 'ArrowRight' });
  h.window.innerWidth = 640; h.nodes.get('workspace')!.width = 640; h.window.emit('resize');
  assert.equal(splitter.tabIndex, -1);
  splitter.emit('keydown', { key: 'ArrowRight' });
  h.window.innerWidth = 1200; h.nodes.get('workspace')!.width = 1006; h.window.emit('resize');
  assert.equal(splitter.tabIndex, 0);
  assert.equal(splitter.attributes['aria-valuenow'], '56');
});
