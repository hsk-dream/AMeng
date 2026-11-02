import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createFieldTable } from '../src/field-table.js';

// 复用项目现有的轻量 DOM 边界模型；字段扫描、选择、分页和状态校验都运行真实模块。
class Target {
  listeners = new Map<string, Set<(event: any) => void>>();
  addEventListener(type: string, listener: (event: any) => void) {
    if (!this.listeners.has(type)) this.listeners.set(type, new Set());
    this.listeners.get(type)!.add(listener);
  }
  removeEventListener(type: string, listener: (event: any) => void) { this.listeners.get(type)?.delete(listener); }
  dispatch(type: string, fields: any = {}) {
    for (const listener of [...this.listeners.get(type) ?? []]) {
      listener({ target: this, button: 0, pointerId: 1, clientX: 0, preventDefault() {}, stopPropagation() {}, ...fields });
    }
  }
}
class Element extends Target {
  children: Element[] = [];
  parentNode: Element | null = null;
  attributes: Record<string, string> = {};
  className = ''; value = ''; checked = false; disabled = false; open = false; tabIndex = 0;
  style: any = {}; captures = new Set<number>();
  private text = '';
  constructor(public tagName: string, public ownerDocument: Document) { super(); this.tagName = tagName.toUpperCase(); }
  get textContent(): string { return this.text + this.children.map(child => child.textContent).join(''); }
  set textContent(value: string) {
    // 浏览器移除焦点所在子树后会将 activeElement 退回 body，避免测试把已脱离 DOM 的旧控件当成仍有焦点。
    if (this.children.some(child => child.contains(this.ownerDocument.activeElement))) this.ownerDocument.activeElement = this.ownerDocument.body;
    for (const child of this.children) child.parentNode = null;
    this.text = value; this.children = [];
  }
  set innerHTML(_value: string) { throw new Error('JSON data must never enter innerHTML'); }
  appendChild(child: Element) { child.parentNode = this; this.children.push(child); return child; }
  contains(node: Element | null): boolean { return this === node || this.children.some(child => child.contains(node)); }
  focus() { if (!this.disabled && this.ownerDocument.body.contains(this)) this.ownerDocument.activeElement = this; }
  setAttribute(name: string, value: string) { this.attributes[name] = value; }
  setPointerCapture(id: number) { this.captures.add(id); }
  hasPointerCapture(id: number) { return this.captures.has(id); }
  releasePointerCapture(id: number) { this.captures.delete(id); }
}
class Document {
  defaultView = new Target();
  body = new Element('body', this);
  activeElement: Element | null = this.body;
  focused = true;
  hasFocus() { return this.focused; }
  createElement(tag: string) { return new Element(tag, this); }
}
const descendants = (node: Element): Element[] => [node, ...node.children.flatMap(descendants)];
const tagged = (node: Element, tag: string) => descendants(node).filter(item => item.tagName === tag.toUpperCase());
const byClass = (node: Element, name: string) => descendants(node).filter(item => item.className.split(' ').includes(name));
function button(node: Element, label: string) {
  const found = tagged(node, 'button').find(item => item.textContent === label || item.attributes['aria-label'] === label);
  assert.ok(found, `Missing button ${label}`); return found;
}
function harness() {
  const document = new Document(); const container = document.createElement('div'); let changes = 0;
  document.body.appendChild(container);
  const table = createFieldTable(container as any, { onChange: () => { changes++; } });
  return { document, container, table, changes: () => changes };
}
const rowTexts = (container: Element) => tagged(container, 'tbody').flatMap(body => tagged(body, 'tr')).map(row => tagged(row, 'td').map(cell => cell.textContent));
const headerPaths = (container: Element) => tagged(container, 'th').filter(th => th.attributes['data-field-path']).map(th => JSON.parse(th.attributes['data-field-path']));
const field = (container: Element, path: Array<string | number>) => {
  const found = byClass(container, 'field-option').find(item => item.attributes['data-field-path'] === JSON.stringify(path));
  assert.ok(found, `Missing field ${JSON.stringify(path)}`); return found;
};

test('message arrays become rows with safe nested paths and distinct missing and null cells', () => {
  const h = harness();
  const first = JSON.parse('{"type":"human","content":"<img src=x onerror=alert(1)>","meta":{"name":"nested"},"a.b":"dot key","__proto__":{"value":"own proto"}}');
  h.table.setData({ unrelated: ['wrong node'], channel_values: { messages: [first, { type: 'ai', content: null }] } }, 'ctx');
  assert.equal(byClass(h.container, 'field-node-select')[0].value, '["channel_values","messages"]');
  assert.deepEqual(headerPaths(h.container), [['type'], ['content'], ['meta', 'name'], ['a.b'], ['__proto__', 'value']]);
  assert.deepEqual(rowTexts(h.container), [['human', '<img src=x onerror=alert(1)>', 'nested', 'dot key', 'own proto'], ['ai', 'null', '—', '—', '—']]);
  assert.equal(tagged(h.container, 'img').length, 0);
  assert.equal(h.changes(), 0);
});

test('node choice and temporarily absent selected fields survive cells and stay isolated by context', () => {
  const h = harness(); const original = { first: [{ value: 'first' }], other: [{ a: 1, b: 2 }] };
  h.table.setData(original, 'ctx');
  const node = byClass(h.container, 'field-node-select')[0]; node.value = '["other"]'; node.dispatch('change');
  button(field(h.container, ['b']), '上移 b').dispatch('click');
  h.table.setData({ other: [{ a: 3 }] }, 'ctx');
  assert.deepEqual(headerPaths(h.container), [['b'], ['a']]);
  assert.deepEqual(rowTexts(h.container), [['—', '3']]);
  h.table.setData({ first: [{ value: 'temporary fallback' }] }, 'ctx');
  assert.match(h.container.textContent, /节点.*不存在|节点.*不可用/);
  h.table.setData(original, 'ctx');
  assert.equal(byClass(h.container, 'field-node-select')[0].value, '["other"]');
  assert.deepEqual(headerPaths(h.container), [['b'], ['a']]);
  h.table.setData(original, 'different database/table/column');
  assert.equal(byClass(h.container, 'field-node-select')[0].value, '["first"]');
  assert.equal(h.changes(), 2);
});

test('field search only filters the picker while checkbox and movement update visible columns', () => {
  const h = harness(); h.table.setData([{ alpha: 1, beta: 2, gamma: 3 }], 'ctx');
  const search = byClass(h.container, 'field-search')[0]; search.value = 'beta'; search.dispatch('input');
  assert.equal(byClass(h.container, 'field-option').length, 1);
  assert.deepEqual(headerPaths(h.container), [['alpha'], ['beta'], ['gamma']]);
  const check = tagged(field(h.container, ['beta']), 'input')[0]; check.checked = false; check.dispatch('change');
  assert.deepEqual(headerPaths(h.container), [['alpha'], ['gamma']]);
  search.value = ''; search.dispatch('input');
  button(field(h.container, ['gamma']), '上移 gamma').dispatch('click');
  assert.deepEqual(headerPaths(h.container), [['gamma'], ['alpha']]);
  const stored = h.table.getState(); const restored = harness(); restored.table.setState(stored); restored.table.setData([{ alpha: 9, beta: 8, gamma: 7 }], 'ctx');
  assert.deepEqual(headerPaths(restored.container), [['gamma'], ['alpha']]);
  assert.equal(restored.changes(), 0);
});

test('keyboard field selection and reordering preserve focus on the same field control after redraw', () => {
  const h = harness(); h.table.setData([{ alpha: 1, beta: 2, gamma: 3, delta: 4 }], 'ctx');
  const check = tagged(field(h.container, ['beta']), 'input')[0]; check.focus(); check.checked = false; check.dispatch('change');
  assert.ok(h.document.activeElement === tagged(field(h.container, ['beta']), 'input')[0], 'checkbox focus should survive redraw');
  const currentCheck = h.document.activeElement!; currentCheck.checked = true; currentCheck.dispatch('change');
  const up = button(field(h.container, ['delta']), '上移 delta'); up.focus(); up.dispatch('click');
  assert.ok(h.document.activeElement === button(field(h.container, ['delta']), '上移 delta'), 'up-button focus should follow the moved field');
  const down = button(field(h.container, ['delta']), '下移 delta'); down.focus(); down.dispatch('click');
  assert.ok(h.document.activeElement === button(field(h.container, ['delta']), '下移 delta'), 'down-button focus should follow the moved field');
  // 移动到边界后原方向按钮会禁用，焦点应退回同字段复选框，继续允许用户操作该字段。
  h.document.activeElement!.dispatch('click');
  assert.ok(h.document.activeElement === tagged(field(h.container, ['delta']), 'input')[0], 'disabled move control should fall back to the field checkbox');
});

test('node changes restore focused select without stealing focus from search or an inactive document', () => {
  const h = harness(); h.table.setData({ first: [{ value: 1 }], second: [{ value: 2 }] }, 'ctx');
  const select = byClass(h.container, 'field-node-select')[0]; select.focus(); select.value = '["second"]'; select.dispatch('change');
  assert.ok(h.document.activeElement === byClass(h.container, 'field-node-select')[0], 'node select should retain keyboard focus');
  const search = byClass(h.container, 'field-search')[0]; search.focus();
  let check = tagged(field(h.container, ['value']), 'input')[0]; check.checked = false; check.dispatch('change');
  assert.ok(h.document.activeElement === search, 'a non-focused field event must not steal search focus');
  check = tagged(field(h.container, ['value']), 'input')[0]; check.focus(); h.document.focused = false;
  check.checked = true; check.dispatch('change');
  assert.ok(h.document.activeElement === h.document.body, 'an inactive document must not receive restored focus');
  assert.equal(h.document.focused, false);
});

test('column resize persists only preference changes and is canceled silently by new data', () => {
  const h = harness(); h.table.setData([{ content: 'private secret body', second: 'value' }], 'ctx');
  let handle = byClass(h.container, 'field-column-resize')[0];
  handle.dispatch('pointerdown', { clientX: 100 }); h.document.defaultView.dispatch('pointermove', { clientX: 210 });
  assert.equal(h.changes(), 0);
  h.document.defaultView.dispatch('pointerup');
  assert.equal(h.changes(), 1);
  assert.equal(tagged(h.container, 'col')[1].style.width, '350px');
  assert.equal(tagged(h.container, 'col')[2].style.width, '240px');
  assert.doesNotMatch(JSON.stringify(h.table.getState()), /private secret body/);
  const restored = harness(); restored.table.setState(h.table.getState()); restored.table.setData([{ content: 'new', second: 'v' }], 'ctx');
  assert.equal(tagged(restored.container, 'col')[1].style.width, '350px');
  handle = byClass(h.container, 'field-column-resize')[0]; handle.dispatch('pointerdown');
  h.document.defaultView.dispatch('pointermove', { clientX: 5000 });
  h.table.setData([{ content: 'next' }], 'ctx');
  assert.equal(h.changes(), 1);
  assert.equal(h.document.defaultView.listeners.get('pointermove')?.size ?? 0, 0);
  assert.equal(handle.captures.size, 0);
});

test('root objects and scalars render one row and arrays page at most fifty rows', () => {
  const h = harness(); h.table.setData({ name: 'object' }, 'object'); assert.deepEqual(rowTexts(h.container), [['object']]);
  h.table.setData(null, 'scalar'); assert.deepEqual(rowTexts(h.container), [['null']]);
  h.table.setData(Array.from({ length: 5000 }, (_, index) => ({ id: index, text: `row ${index}` })), 'rows');
  assert.equal(rowTexts(h.container).length, 50);
  assert.match(h.container.textContent, /5000/);
  assert.match(h.container.textContent, /扫描/);
  assert.ok(descendants(h.container).length < 1500);
  button(h.container, '下一页').dispatch('click'); assert.deepEqual(rowTexts(h.container)[0], ['50', 'row 50']);
  button(h.container, '上一页').dispatch('click'); assert.deepEqual(rowTexts(h.container)[0], ['0', 'row 0']);
});

test('field discovery and selection stay bounded with an explicit limit notice', () => {
  const h = harness(); h.table.setData([Object.fromEntries(Array.from({ length: 3000 }, (_, index) => [`field${index}`, index]))], 'wide');
  assert.ok(byClass(h.container, 'field-option').length <= 128);
  assert.ok(headerPaths(h.container).length <= 24);
  assert.match(h.container.textContent, /上限|限制/);
  assert.ok(descendants(h.container).length < 1500);
});

test('an initially empty array discovers columns later while an explicit empty selection remains empty', () => {
  const h = harness(); h.table.setData({ channel_values: { messages: [] } }, 'ctx');
  const restored = harness(); restored.table.setState(h.table.getState());
  restored.table.setData({ channel_values: { messages: [{ content: 'first message' }] } }, 'ctx');
  assert.deepEqual(headerPaths(restored.container), [['content']]);
  const check = tagged(field(restored.container, ['content']), 'input')[0]; check.checked = false; check.dispatch('change');
  restored.table.setData({ channel_values: { messages: [{ content: 'second message' }] } }, 'ctx');
  assert.deepEqual(headerPaths(restored.container), []);
});

test('keyboard resize clamps widths and preference restoration never emits a user change', () => {
  const h = harness(); h.table.setData([{ value: 'sample' }], 'ctx');
  const handle = byClass(h.container, 'field-column-resize')[0];
  for (let index = 0; index < 30; index++) handle.dispatch('keydown', { key: 'ArrowLeft' });
  assert.equal(tagged(h.container, 'col')[1].style.width, '96px');
  const before = h.changes(); handle.dispatch('keydown', { key: 'ArrowLeft' }); assert.equal(h.changes(), before);
  handle.dispatch('keydown', { key: 'Home' }); assert.equal(tagged(h.container, 'col')[1].style.width, '240px');
  const state = h.table.getState(); const after = h.changes(); h.table.setState(state); assert.equal(h.changes(), after);
});

test('expanded long strings remain fully reachable in bounded pages without broken surrogate pairs', () => {
  const h = harness(); const content = 'a'.repeat(8191) + '😀' + 'b'.repeat(10000) + '结束';
  h.table.setData([{ content }], 'long'); assert.ok(h.container.textContent.length < 2000);
  const details = byClass(h.container, 'field-cell-expand')[0]; details.open = true; details.dispatch('toggle');
  let reconstructed = '';
  for (let page = 0; page < 8; page++) {
    const pre = tagged(details, 'pre')[0]; assert.ok(pre.textContent.length <= 8193);
    assert.doesNotMatch(pre.textContent, /^[\uDC00-\uDFFF]|[\uD800-\uDBFF]$/); reconstructed += pre.textContent;
    const next = button(details, '下一段'); if (next.disabled) break; next.dispatch('click');
  }
  assert.equal(reconstructed, content);
});

test('malformed persisted state cannot inject inherited paths or unbounded column widths', () => {
  const h = harness(); h.table.setState({ version: 1, contexts: [null, { key: 'ctx', node: [], nodes: [
    { path: [], fields: [['constructor'], ['ok'], ['bad', {}]], widths: [{ path: ['ok'], width: 1e9 }, { path: ['constructor'], width: '999px' }] }
  ] }] });
  h.table.setData([{ ok: 'safe' }], 'ctx');
  assert.deepEqual(headerPaths(h.container), [['constructor'], ['ok']]);
  assert.deepEqual(rowTexts(h.container), [['—', 'safe']]);
  assert.equal(tagged(h.container, 'col')[2].style.width, '1600px');
  h.table.setState({ version: 1, contexts: 'corrupt' });
  assert.equal(h.changes(), 0);
});

test('state is a detached bounded preference snapshot and clear/dispose release active drag listeners', () => {
  const h = harness();
  for (let index = 0; index < 100; index++) h.table.setData([{ content: 'secret data value' }], `context-${index}`);
  const state: any = h.table.getState();
  assert.ok(state.contexts.length <= 24); assert.ok(JSON.stringify(state).length <= 131072);
  state.contexts[0].key = 'tampered'; assert.doesNotMatch(JSON.stringify(h.table.getState()), /tampered|secret data value/);
  const handle = byClass(h.container, 'field-column-resize')[0]; handle.dispatch('pointerdown');
  h.table.clear('请选择一个已解码单元格'); assert.equal(h.container.textContent, '请选择一个已解码单元格');
  assert.equal(h.document.defaultView.listeners.get('pointermove')?.size ?? 0, 0);
  h.table.setData([{ content: 'again' }], 'context-99');
  byClass(h.container, 'field-column-resize')[0].dispatch('pointerdown'); h.table.dispose();
  assert.equal(h.document.defaultView.listeners.get('pointermove')?.size ?? 0, 0);
  assert.equal(h.changes(), 0);
});

test('clear and dispose empty retained display containers while clear preserves reusable field preferences', () => {
  const h = harness(); h.table.setData([{ content: 'synthetic private body '.repeat(1000), type: 'human' }], 'ctx');
  const details = byClass(h.container, 'field-cell-expand')[0]; details.open = true; details.dispatch('toggle');
  const displays = ['field-picker', 'field-grid-scroll', 'field-table-pagination', 'field-table-notice'];
  const previous = displays.map(name => byClass(h.container, name)[0]); const state = h.table.getState();
  h.table.clear('等待下一个单元格');
  assert.ok(previous.every(node => node.textContent === ''), 'cleared display containers must no longer retain rendered cell text');
  assert.equal(h.container.textContent, '等待下一个单元格'); assert.deepEqual(h.table.getState(), state);
  h.table.setData([{ content: 'new cell', type: 'ai' }], 'ctx');
  assert.deepEqual(rowTexts(h.container), [['new cell', 'ai']]);
  const current = displays.map(name => byClass(h.container, name)[0]); h.table.dispose();
  assert.ok(current.every(node => node.textContent === ''), 'disposed display containers must release their rendered descendants');
  assert.equal(h.container.textContent, ''); assert.equal(h.changes(), 0);
});
