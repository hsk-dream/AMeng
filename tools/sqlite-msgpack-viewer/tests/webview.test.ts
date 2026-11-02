import assert from 'node:assert/strict';
import { test } from 'node:test';

import * as ui from '../src/webview.js';

// 只替代浏览器 DOM 边界；实际树构建、分页和请求时序均使用生产实现。
class Element {
  tagName: string;
  children: Element[] = [];
  attributes: Record<string, string> = {};
  listeners = new Map<string, Array<(event: any) => void>>();
  className = '';
  disabled = false;
  hidden = false;
  open = false;
  value = '';
  title = '';
  tabIndex = 0;
  focused = false;
  checked = false;
  style: any = { setProperty(name: string, value: string) { this[name] = value; }, getPropertyValue(name: string) { return this[name] ?? ''; } };
  captures = new Set<number>();
  private ownText = '';
  constructor(tag: string, public ownerDocument: Document) { this.tagName = tag.toUpperCase(); }
  get textContent(): string { return this.ownText + this.children.map(child => child.textContent).join(''); }
  set textContent(value: string) { this.ownText = value; this.children = []; }
  set innerHTML(_value: string) { throw new Error('Database content must not enter innerHTML'); }
  appendChild(child: Element) { this.children.push(child); return child; }
  insertBefore(child: Element, next: Element | null) { this.children.splice(next ? this.children.indexOf(next) : this.children.length, 0, child); return child; }
  get firstChild() { return this.children[0] ?? null; }
  getBoundingClientRect() { return { left: 0, width: 1006 }; }
  setPointerCapture(id: number) { this.captures.add(id); }
  hasPointerCapture(id: number) { return this.captures.has(id); }
  releasePointerCapture(id: number) { this.captures.delete(id); }
  setAttribute(name: string, value: string) { this.attributes[name] = value; }
  addEventListener(type: string, fn: (event: any) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), fn]);
  }
  removeEventListener(type: string, fn: (event: any) => void) { this.listeners.set(type, (this.listeners.get(type) ?? []).filter(item => item !== fn)); }
  focus() { this.focused = true; }
  dispatch(type: string, fields: Record<string, any> = {}) {
    for (const fn of this.listeners.get(type) ?? []) fn({ target: this, preventDefault() {}, stopPropagation() {}, ...fields });
  }
  get classList() {
    return {
      add: (name: string) => { this.className += ` ${name}`; },
      remove: (name: string) => { this.className = this.className.split(' ').filter(part => part !== name).join(' '); }
    };
  }
}

class Document {
  ids = new Map<string, Element>();
  body = new Element('body', this);
  createElement(tag: string) { return new Element(tag, this); }
  getElementById(id: string) { return this.ids.get(id)!; }
  create(id: string, tag = 'div') { const element = this.createElement(tag); this.ids.set(id, element); return element; }
}

function descendants(element: Element): Element[] {
  return [element, ...element.children.flatMap(descendants)];
}

function button(element: Element, label: string) {
  const found = descendants(element).find(node => node.tagName === 'BUTTON' && node.textContent.includes(label));
  assert.ok(found, `Expected button: ${label}`);
  return found;
}

function harness() {
  const document = new Document();
  for (const id of ['file-name', 'database-path', 'table-select', 'refresh', 'previous', 'next', 'page-position',
    'page-status', 'grid', 'detail-title', 'detail-meta', 'detail-status', 'json-tree', 'raw-text', 'hex-text',
    'raw-notice', 'open-json', 'copy-json', 'tab-json', 'tab-raw', 'tab-hex', 'tab-fields', 'panel-json', 'panel-raw', 'panel-hex', 'panel-fields',
    'workspace', 'pane-splitter', 'field-table', 'detail-toggle', 'table-area', 'detail-area']) {
    document.create(id);
  }
  const sent: any[] = [];
  let receive!: (event: any) => void;
  const window = {
    innerWidth: 1200,
    addEventListener(type: string, listener: (event: any) => void) { if (type === 'message') receive = listener; },
    removeEventListener() {}
  };
  ui.createViewer(document as any, { postMessage: (message: any) => sent.push(message) }, window as any);
  const deliver = (message: any) => receive({ data: message });
  return { document, sent, deliver, reply(request: any, data: any) { deliver({ id: request.id, ok: true, data }); } };
}

const flush = async () => { await new Promise<void>(resolve => setImmediate(resolve)); };

async function openedViewer() {
  const h = harness();
  assert.deepEqual(h.sent[0], { type: 'ready' });
  h.deliver({ type: 'init', fileName: 'fixture.db', database: '/fixture.db' });
  h.reply(h.sent.at(-1), [{ name: 'writes' }, { name: 'checkpoints' }]);
  await flush();
  assert.equal(h.sent.at(-1).table, 'checkpoints');
  h.reply(h.sent.at(-1), {
    pageId: 'p1', table: 'checkpoints', offset: 0, limit: 50, hasNext: true,
    columns: [{ name: 'checkpoint', type: 'BLOB', decoder: 'langgraph' }],
    rows: [[{ text: '{messages: […]}', storageClass: 'blob', byteLength: 100, decoded: true }],
      [{ text: '<script>raw</script>', storageClass: 'blob', byteLength: 3, decoded: false }]]
  });
  await flush();
  return h;
}

test('lazy JSON tree pages long message arrays and exposes nested message text safely', () => {
  const document = new Document();
  const tree = document.create('tree');
  ui.createJsonTree(tree as any, { messages: [{ content: 'first' }, { content: '<img src=x onerror=alert(1)>' }, { content: 'last' }] }, { pageSize: 2 });
  const messages = descendants(tree).find(node => node.tagName === 'DETAILS' && node.children[0]?.textContent.startsWith('"messages"'))!;
  assert.ok(messages);
  assert.doesNotMatch(tree.textContent, /first/);
  messages.open = true; messages.dispatch('toggle');
  const first = descendants(messages).find(node => node.tagName === 'DETAILS' && node.textContent.startsWith('[0]'))!;
  first.open = true; first.dispatch('toggle');
  assert.match(tree.textContent, /first/);
  button(messages, '下一页').dispatch('click');
  assert.doesNotMatch(messages.textContent, /first/);
  const last = descendants(messages).find(node => node.tagName === 'DETAILS' && node.textContent.startsWith('[2]'))!;
  last.open = true; last.dispatch('toggle');
  assert.match(tree.textContent, /last/);
  button(messages, '上一页').dispatch('click');
  const second = descendants(messages).find(node => node.tagName === 'DETAILS' && node.textContent.startsWith('[1]'))!;
  second.open = true; second.dispatch('toggle');
  assert.match(tree.textContent, /<img src=x onerror=alert\(1\)>/);
  assert.equal(descendants(tree).filter(node => node.tagName === 'IMG').length, 0);
});

test('cell requests ignore older selections and full JSON actions carry only retained cell identity', async () => {
  const h = await openedViewer();
  const cells = descendants(h.document.getElementById('grid')).filter(node => node.className.includes('cell-button'));
  cells[0].dispatch('click'); const old = h.sent.at(-1);
  cells[1].dispatch('click'); const current = h.sent.at(-1);
  assert.equal(h.document.getElementById('open-json').disabled, true);
  h.reply(current, { table: 'checkpoints', column: 'checkpoint', row: 2, storageClass: 'blob', byteLength: 3,
    decoder: 'msgpack', json: '{"content":"new"}', rawText: 'original new', hex: '01 02 03', rawTruncated: false });
  await flush();
  h.reply(old, { table: 'checkpoints', column: 'checkpoint', row: 1, storageClass: 'blob', byteLength: 100,
    decoder: 'msgpack', json: '{"content":"stale"}', rawText: 'original old', hex: 'ff', rawTruncated: false });
  await flush();
  assert.match(h.document.getElementById('json-tree').textContent, /new/);
  assert.doesNotMatch(h.document.getElementById('json-tree').textContent, /stale/);
  assert.equal(h.document.getElementById('raw-text').textContent, 'original new');
  h.document.getElementById('open-json').dispatch('click');
  assert.deepEqual(h.sent.at(-1), { id: h.sent.at(-1).id, type: 'openJson', pageId: 'p1', rowIndex: 1, column: 'checkpoint' });
});

test('configuration changes clear decoded details and discard pending reads before reloading', async () => {
  const h = await openedViewer();
  button(h.document.getElementById('grid'), '解码方式').dispatch('click');
  assert.equal(h.sent.at(-1).type, 'configure');
  const cells = descendants(h.document.getElementById('grid')).filter(node => node.className.includes('cell-button'));
  cells[0].dispatch('click'); const pending = h.sent.at(-1);
  h.deliver({ type: 'configurationChanged' });
  assert.equal(h.sent.at(-1).type, 'page');
  assert.equal(h.document.getElementById('open-json').disabled, true);
  h.reply(pending, { table: 'checkpoints', column: 'checkpoint', row: 1, storageClass: 'blob', byteLength: 2,
    decoder: 'msgpack', json: '{"content":"obsolete"}', rawText: 'old', hex: '01', rawTruncated: false });
  await flush();
  assert.doesNotMatch(h.document.getElementById('json-tree').textContent, /obsolete/);
});

test('malformed decoded cells keep their raw text and Hex accessible with bounded-prefix notice', async () => {
  const h = await openedViewer();
  const cell = descendants(h.document.getElementById('grid')).find(node => node.className.includes('cell-button'))!;
  cell.dispatch('click');
  h.reply(h.sent.at(-1), { table: 'checkpoints', column: 'checkpoint', row: 1, storageClass: 'blob', byteLength: 20_000_000,
    decoder: 'msgpack', json: null, error: '解码失败：超过 16 MiB 限制', rawText: '<script>raw</script>', hex: 'c1 ff', rawTruncated: true });
  await flush();
  assert.match(h.document.getElementById('detail-status').textContent, /16 MiB/);
  assert.equal(h.document.getElementById('raw-text').textContent, '<script>raw</script>');
  assert.match(h.document.getElementById('hex-text').textContent, /c1 ff/);
  assert.match(h.document.getElementById('raw-notice').textContent, /前缀/);
  assert.equal(h.document.getElementById('open-json').disabled, true);
  h.document.getElementById('tab-hex').dispatch('click');
  assert.equal(h.document.getElementById('panel-hex').hidden, false);
});

test('changing tables discards a pending previous-page response and clears old cell actions', async () => {
  const h = await openedViewer();
  h.document.getElementById('next').dispatch('click');
  const pendingPage = h.sent.at(-1);
  assert.equal(pendingPage.offset, 50);
  assert.equal(h.document.getElementById('open-json').disabled, true);
  h.document.getElementById('table-select').value = 'writes';
  h.document.getElementById('table-select').dispatch('change');
  const newPage = h.sent.at(-1);
  h.reply(newPage, { pageId: 'writes-1', table: 'writes', offset: 0, limit: 50, hasNext: false,
    columns: [{ name: 'value', type: 'TEXT' }], rows: [[{ text: 'current table', storageClass: 'text', decoded: false }]] });
  await flush();
  h.reply(pendingPage, { pageId: 'old-2', table: 'checkpoints', offset: 50, limit: 50, hasNext: true,
    columns: [{ name: 'checkpoint', type: 'BLOB' }], rows: [[{ text: 'stale table', storageClass: 'blob', decoded: false }]] });
  await flush();
  assert.match(h.document.getElementById('grid').textContent, /current table/);
  assert.doesNotMatch(h.document.getElementById('grid').textContent, /stale table/);
  assert.equal(h.document.getElementById('next').disabled, true);
});

test('long message strings remain fully reachable without splitting surrogate pairs', () => {
  const document = new Document();
  const tree = document.create('tree');
  const content = 'a'.repeat(16383) + '😀' + 'b'.repeat(20000) + '结束';
  ui.createJsonTree(tree as any, { content });
  assert.ok(descendants(tree).length < 12, 'Long text is initially collapsed');
  const text = descendants(tree).find(node => node.tagName === 'DETAILS' && node.children[0]?.textContent.startsWith('"content"'))!;
  text.open = true; text.dispatch('toggle');
  let complete = '';
  for (let page = 0; page < 5; page++) {
    const pre = descendants(text).find(node => node.tagName === 'PRE')!;
    assert.ok(pre.textContent.length <= 16385);
    assert.doesNotMatch(pre.textContent, /^[\uDC00-\uDFFF]|[\uD800-\uDBFF]$/);
    complete += pre.textContent;
    const next = button(text, '下一页');
    if (next.disabled) break;
    next.dispatch('click');
  }
  assert.equal(complete, content);
});

test('large arrays keep only one bounded page of DOM while every item remains reachable', () => {
  const document = new Document();
  const tree = document.create('tree');
  ui.createJsonTree(tree as any, Array.from({ length: 5000 }, (_, index) => `item-${index}`));
  for (let page = 0; page < 50; page++) {
    assert.ok(descendants(tree).length < 120);
    if (page === 49) {
      assert.match(tree.textContent, /item-4999/);
      assert.equal(button(tree, '下一页').disabled, true);
    } else button(tree, '下一页').dispatch('click');
  }
});

test('configuration update failures remain visible after the current table is reloaded', async () => {
  const h = await openedViewer();
  h.deliver({ type: 'configurationChanged', error: '工作线程无法应用配置' });
  h.reply(h.sent.at(-1), { pageId: 'after-error', table: 'checkpoints', offset: 0, limit: 50, hasNext: false,
    columns: [{ name: 'checkpoint', type: 'BLOB' }], rows: [] });
  await flush();
  assert.match(h.document.getElementById('page-status').textContent, /工作线程无法应用配置/);
  assert.equal(h.document.getElementById('open-json').disabled, true);
});

test('Hex groups the original bytes into sixteen-byte rows with exact offsets', async () => {
  const h = await openedViewer();
  const cell = descendants(h.document.getElementById('grid')).find(node => node.className.includes('cell-button'))!;
  cell.dispatch('click');
  h.reply(h.sent.at(-1), { table: 'checkpoints', column: 'checkpoint', row: 0, storageClass: 'blob', byteLength: 18,
    decoder: null, json: null, rawText: 'original', hex: '000102030405060708090a0b0c0d0e0f1011', rawTruncated: false });
  await flush();
  assert.equal(h.document.getElementById('hex-text').textContent,
    '00000000  00 01 02 03 04 05 06 07 08 09 0a 0b 0c 0d 0e 0f\n00000010  10 11');
});

test('column headers show configured decoder even when the first row resolves to a different decoder', async () => {
  const h = harness();
  h.deliver({ type: 'init', mode: 'main', fileName: 'fixture.db', database: '/fixture.db' });
  h.reply(h.sent.at(-1), [{ name: 'writes' }]);
  await flush();
  h.reply(h.sent.at(-1), { pageId: 'headers', table: 'writes', offset: 0, limit: 50, hasNext: false,
    columns: [{ name: 'value', type: 'BLOB', decoder: 'auto' }, { name: 'named', type: 'BLOB', decoder: 'auto', typeColumn: 'kind' },
      { name: 'plain', type: 'TEXT', decoder: 'none' }, { name: 'pack', type: 'BLOB', decoder: 'msgpack' },
      { name: 'graph', type: 'BLOB', decoder: 'langgraph' }, { name: 'json', type: 'TEXT', decoder: 'json' }],
    rows: [[{ text: 'decoded', decoded: true, decoder: 'msgpack', storageClass: 'blob' }, ...Array.from({ length: 5 }, () => ({ text: '', decoded: false, storageClass: 'null' }))]] });
  await flush();
  const labels = descendants(h.document.getElementById('grid')).filter(node => node.className === 'configure-button').map(node => node.textContent);
  assert.deepEqual(labels, ['解码方式：自动（type）', '解码方式：自动（kind）', '解码方式：不解码', '解码方式：MessagePack', '解码方式：LangGraph', '解码方式：JSON']);
});

test('detail-only view receives selected cell updates without requesting tables and exports only the retained identity', async () => {
  const h = harness();
  h.deliver({ type: 'init', mode: 'detail', fileName: 'fixture.db', database: '/fixture.db' });
  // 断言当前快照，避免类型断言把后续还会追加 RPC 的可变消息数组收窄为 ready 消息。
  assert.deepEqual([...h.sent], [{ type: 'ready' }]);
  assert.equal(h.document.getElementById('table-area').hidden, true);
  assert.equal(h.document.getElementById('detail-toggle').textContent, '嵌回主窗口');
  h.deliver({ type: 'detailUpdate', identity: { pageId: 'child-page', rowIndex: 3, column: 'value' },
    contextKey: '["/fixture.db","writes","value"]', title: 'value · 第 4 行',
    details: { storageClass: 'blob', byteLength: 12, decoder: 'json', json: '{"messages":[{"content":"safe text"}]}', rawText: 'raw child', hex: '01', rawTruncated: false } });
  assert.equal(h.document.getElementById('detail-title').textContent, 'value · 第 4 行');
  assert.equal(h.document.getElementById('raw-text').textContent, 'raw child');
  h.document.getElementById('open-json').dispatch('click');
  assert.deepEqual(h.sent.at(-1), { id: h.sent.at(-1).id, type: 'openJson', pageId: 'child-page', rowIndex: 3, column: 'value' });
  h.deliver({ type: 'detailUpdate', details: null, identity: null, contextKey: '', title: '单元格详情' });
  assert.equal(h.document.getElementById('open-json').disabled, true);
  assert.equal(h.document.getElementById('raw-text').textContent, '');
});

test('detail tabs remain selected across cell reads and refresh and support all four keyboard destinations', async () => {
  const h = await openedViewer();
  h.document.getElementById('tab-json').dispatch('keydown', { key: 'End' });
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  assert.equal(h.document.getElementById('tab-fields').focused, true);
  const cells = descendants(h.document.getElementById('grid')).filter(node => node.className.includes('cell-button'));
  cells[0].dispatch('click');
  h.reply(h.sent.at(-1), { storageClass: 'blob', byteLength: 12, decoder: 'json', json: '{"messages":[{"content":"hello"}]}', rawText: 'raw', hex: '01', rawTruncated: false });
  await flush();
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  cells[1].dispatch('click');
  h.reply(h.sent.at(-1), { storageClass: 'blob', byteLength: 12, decoder: 'json', json: '{"messages":[{"content":"world"}]}', rawText: 'raw', hex: '01', rawTruncated: false });
  await flush();
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  h.document.getElementById('refresh').dispatch('click');
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  h.document.getElementById('tab-fields').dispatch('keydown', { key: 'ArrowRight' });
  assert.equal(h.document.getElementById('panel-json').hidden, false);
  h.document.getElementById('tab-json').dispatch('keydown', { key: 'ArrowLeft' });
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  assert.equal(h.sent.filter(message => message.type === 'detailViewState').at(-1)?.viewState.activeTab, 'fields');
});

test('detaching and docking transfer tab preferences without letting hidden main details overwrite child state', async () => {
  const h = await openedViewer();
  h.document.getElementById('tab-hex').dispatch('click');
  h.document.getElementById('detail-toggle').dispatch('click');
  assert.equal(h.sent.at(-1).type, 'detachDetails');
  assert.equal(h.sent.at(-1).viewState.activeTab, 'hex');
  h.deliver({ type: 'detailMode', detached: true });
  assert.equal(h.document.getElementById('detail-area').hidden, true);
  assert.equal(h.document.getElementById('pane-splitter').hidden, true);
  const ratio = h.document.getElementById('workspace').style.getPropertyValue('--table-fr');
  h.document.getElementById('pane-splitter').dispatch('keydown', { key: 'ArrowRight' });
  assert.equal(h.document.getElementById('workspace').style.getPropertyValue('--table-fr'), ratio);
  const before = h.sent.filter(message => message.type === 'detailViewState').length;
  h.document.getElementById('tab-json').dispatch('click');
  assert.equal(h.sent.filter(message => message.type === 'detailViewState').length, before);
  h.deliver({ type: 'detailMode', detached: false, viewState: { activeTab: 'fields', fields: {} } });
  assert.equal(h.document.getElementById('detail-area').hidden, false);
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  assert.equal(h.document.getElementById('workspace').style.getPropertyValue('--table-fr'), ratio);
  const child = harness();
  child.deliver({ type: 'init', mode: 'detail', fileName: 'fixture.db', database: '/fixture.db' });
  child.document.getElementById('tab-raw').dispatch('click');
  child.document.getElementById('detail-toggle').dispatch('click');
  assert.equal(child.sent.at(-1).type, 'dockDetails');
  assert.equal(child.sent.at(-1).viewState.activeTab, 'raw');
});

test('field preferences follow details between windows while cell contents and hidden-main preferences stay private', async () => {
  const h = await openedViewer();
  const cellNodes = descendants(h.document.getElementById('grid')).filter(node => node.className.includes('cell-button'));
  const detail = (content: string) => ({ storageClass: 'blob', byteLength: 12, decoder: 'json',
    json: JSON.stringify({ messages: [{ content, type: 'human' }] }), rawText: 'raw', hex: '01', rawTruncated: false });
  const headers = (document: Document) => descendants(document.getElementById('field-table')).filter(node => node.attributes['data-field-path'] && node.tagName === 'TH').map(node => node.attributes['data-field-path']);
  cellNodes[0].dispatch('click'); h.reply(h.sent.at(-1), detail('private message one')); await flush();
  assert.deepEqual(headers(h.document), ['["content"]', '["type"]']);
  const typeField = descendants(h.document.getElementById('field-table')).find(node => node.className === 'field-option' && node.attributes['data-field-path'] === '["type"]')!;
  const checkbox = descendants(typeField).find(node => node.tagName === 'INPUT')!;
  checkbox.checked = false; checkbox.dispatch('change');
  assert.deepEqual(headers(h.document), ['["content"]']);
  assert.equal(h.sent.at(-1).type, 'detailViewState');
  assert.doesNotMatch(JSON.stringify(h.sent.at(-1).viewState), /private message one/);
  h.document.getElementById('detail-toggle').dispatch('click');
  const transferred = h.sent.at(-1).viewState;
  h.deliver({ type: 'detailMode', detached: true });
  const child = harness();
  child.deliver({ type: 'init', mode: 'detail', fileName: 'fixture.db', database: '/fixture.db' });
  child.deliver({ type: 'detailUpdate', identity: { pageId: 'p1', rowIndex: 0, column: 'checkpoint' },
    contextKey: '["/fixture.db","checkpoints","checkpoint"]', title: 'checkpoint', details: detail('private message one'), viewState: transferred });
  assert.deepEqual(headers(child.document), ['["content"]']);
  child.document.getElementById('tab-fields').dispatch('click');
  const counts = h.sent.filter(message => message.type === 'detailViewState').length;
  cellNodes[1].dispatch('click'); h.reply(h.sent.at(-1), detail('private message two')); await flush();
  assert.equal(h.sent.filter(message => message.type === 'detailViewState').length, counts);
  child.deliver({ type: 'detailUpdate', identity: { pageId: 'p1', rowIndex: 1, column: 'checkpoint' },
    contextKey: '["/fixture.db","checkpoints","checkpoint"]', title: 'checkpoint', details: detail('private message two') });
  assert.deepEqual(headers(child.document), ['["content"]']);
  h.deliver({ type: 'detailMode', detached: false, viewState: child.sent.at(-1).viewState });
  assert.deepEqual(headers(h.document), ['["content"]']);
  assert.equal(h.document.getElementById('panel-fields').hidden, false);
  assert.match(h.document.getElementById('field-table').textContent, /private message two/);
  assert.doesNotMatch(h.document.getElementById('field-table').textContent, /private message one/);
});

test('docking after the main selection is invalidated clears stale field rows', async () => {
  const h = await openedViewer();
  const cell = descendants(h.document.getElementById('grid')).find(node => node.className.includes('cell-button'))!;
  cell.dispatch('click'); h.reply(h.sent.at(-1), { storageClass: 'blob', byteLength: 1, decoder: 'json',
    json: '[{"content":"stale field row"}]', rawText: 'raw', hex: '01', rawTruncated: false }); await flush();
  h.deliver({ type: 'detailMode', detached: true });
  h.document.getElementById('refresh').dispatch('click');
  h.deliver({ type: 'detailMode', detached: false, viewState: { activeTab: 'fields', fields: {} } });
  assert.doesNotMatch(h.document.getElementById('field-table').textContent, /stale field row/);
  assert.equal(h.document.getElementById('open-json').disabled, true);
});
