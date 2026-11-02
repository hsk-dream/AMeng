const PAGE_SIZE = 50;
const MAX_FIELDS = 128;
const MAX_SELECTED = 24;
const MAX_CONTEXTS = 24;
const MAX_NODE_LAYOUTS = 8;
const MAX_STATE_SIZE = 128 * 1024;
const DEFAULT_WIDTH = 240;
const MIN_WIDTH = 96;
const MAX_WIDTH = 1600;
const TEXT_CHUNK = 8192;
const MISSING = Symbol('missing');
const own = (value, key) => Object.prototype.hasOwnProperty.call(value, key);
const pathKey = path => JSON.stringify(path);
const clampWidth = width => Math.round(Math.min(MAX_WIDTH, Math.max(MIN_WIDTH, width)));

/** 路径始终保存独立 token，不按点分割，也不沿原型链读取 constructor/__proto__。 */
function readPath(value, path) {
  for (const token of path) {
    if (value === null || typeof value !== 'object' || !own(value, token)) return MISSING;
    value = value[token];
  }
  return value;
}

function validPath(path) {
  return Array.isArray(path) && path.length <= 16 && path.every(token =>
    (typeof token === 'string' && token.length <= 256) || (Number.isSafeInteger(token) && token >= 0)) &&
    pathKey(path).length <= 2048;
}

function labelPath(path, root = '值') {
  if (!path.length) return root;
  return path.map((token, index) => typeof token === 'number' ? `[${token}]` :
    /^[A-Za-z_$][\w$]*$/.test(token) ? `${index ? '.' : ''}${token}` : `[${JSON.stringify(token)}]`).join('');
}

/** 节点发现只扫描有限深度与每个数组前 5 项，避免大消息历史生成大量下拉选项。 */
function discoverNodes(value) {
  const nodes = [{ path: [], value }]; const seen = new WeakSet();
  let visits = 0; let limited = false;
  function walk(item, path) {
    if (++visits > 2000 || path.length > 12 || !validPath(path) || nodes.length >= 64) { limited = true; return; }
    if (!item || typeof item !== 'object' || seen.has(item)) return;
    seen.add(item);
    if (Array.isArray(item)) {
      if (path.length) nodes.push({ path, value: item });
      if (item.length > 5) limited = true;
      for (let index = 0; index < Math.min(5, item.length); index++) {
        if (visits >= 2000 || nodes.length >= 64) { limited = true; break; }
        walk(item[index], [...path, index]);
      }
    } else {
      for (const key in item) {
        if (!own(item, key)) continue;
        if (visits >= 2000 || nodes.length >= 64) { limited = true; break; }
        if (key.length > 256) { visits++; limited = true; continue; }
        walk(item[key], [...path, key]);
      }
    }
  }
  walk(value, []);
  // 常见 LangGraph 消息路径直接查找，不因其它分支先耗尽扫描预算而失去默认入口。
  const messagesPath = ['channel_values', 'messages']; const messages = readPath(value, messagesPath);
  if (Array.isArray(messages) && !nodes.some(node => pathKey(node.path) === pathKey(messagesPath))) {
    if (nodes.length >= 64) nodes.pop();
    nodes.push({ path: messagesPath, value: messages });
  }
  return { nodes, limited };
}

/** 字段以叶子为列，嵌套数组作为一个值；只扫描前 200 行、3000 个节点及 128 个字段。 */
function discoverFields(rows) {
  const fields = new Map(); let visits = 0; let limited = rows.length > 200;
  function add(path) {
    if (!validPath(path)) { limited = true; return; }
    const key = pathKey(path);
    if (!fields.has(key)) {
      if (fields.size >= MAX_FIELDS) { limited = true; return; }
      fields.set(key, path);
    }
  }
  function walk(value, path, ancestors) {
    if (++visits > 3000) { limited = true; return; }
    if (!value || typeof value !== 'object' || Array.isArray(value)) { add(path); return; }
    if (path.length >= 12 || ancestors.has(value)) { limited = true; add(path); return; }
    ancestors.add(value); let hasFields = false;
    for (const key in value) {
      if (!own(value, key)) continue;
      hasFields = true;
      if (visits >= 3000 || fields.size >= MAX_FIELDS) { limited = true; break; }
      if (key.length > 256) { visits++; limited = true; continue; }
      walk(value[key], [...path, key], ancestors);
    }
    ancestors.delete(value);
    if (!hasFields) add(path);
  }
  for (let index = 0; index < Math.min(rows.length, 200); index++) {
    if (visits >= 3000 || fields.size >= MAX_FIELDS) { limited = true; break; }
    walk(rows[index], [], new Set());
  }
  return { fields, limited };
}

/** 复合值预览限制节点、深度和字符预算；完整结构仍可在同级 JSON 树查看。 */
function cellText(value) {
  if (value === MISSING) return '—';
  if (value === null) return 'null';
  if (typeof value !== 'object') return String(value);
  let output = ''; let visits = 0; let truncated = false; const seen = new Set();
  const write = text => {
    const remaining = TEXT_CHUNK - output.length;
    if (text.length > remaining) { output += text.slice(0, Math.max(0, remaining)); truncated = true; }
    else output += text;
  };
  function walk(item, depth) {
    if (output.length >= TEXT_CHUNK || ++visits > 256 || depth > 10) { truncated = true; return; }
    if (item === null || typeof item !== 'object') {
      if (typeof item === 'string') {
        // 先截短再转义，防止一个超长字符串让临时 JSON 结果突破预算。
        if (item.length > TEXT_CHUNK) truncated = true;
        write(JSON.stringify(item.slice(0, TEXT_CHUNK)));
      } else write(String(item));
      return;
    }
    if (seen.has(item)) { write('"[循环引用]"'); return; }
    seen.add(item); const array = Array.isArray(item); write(array ? '[' : '{'); let count = 0;
    for (const key in item) {
      if (!own(item, key)) continue;
      if (output.length >= TEXT_CHUNK || visits >= 256) { truncated = true; break; }
      if (count++) write(', ');
      if (!array) write(`${JSON.stringify(key.slice(0, 256))}: `);
      walk(item[key], depth + 1);
    }
    write(array ? ']' : '}'); seen.delete(item);
  }
  walk(value, 0);
  return output + (truncated ? '\n…结构预览达到上限，请在 JSON 树查看完整内容。' : '');
}

/**
 * 无外部依赖的字段表格。持久化只包含路径、顺序与列宽，不含单元格正文。
 * setData/setState/clear 都是程序性更新，不回调 onChange，防止主从详情面板互相广播。
 */
export function createFieldTable(container, { onChange } = {}) {
  const document = container.ownerDocument; const view = document.defaultView;
  let contexts = new Map(); let currentKey = ''; let currentValue; let hasData = false;
  let disposed = false; let stopDrag = null; let active = null; let rows = [];
  let available = new Map(); let page = 0; let searchText = ''; let notices = [];
  let picker; let grid; let pagination; let notice;
  container.className = `${container.className || ''} field-table`.trim();

  const element = (tag, className = '', text) => {
    const node = document.createElement(tag); if (className) node.className = className;
    if (text !== undefined) node.textContent = text; return node;
  };
  const makeButton = (text, action, label = text) => {
    const node = element('button', '', text); node.type = 'button'; node.setAttribute('aria-label', label);
    node.addEventListener('click', () => { if (!disposed && !node.disabled) action(); }); return node;
  };
  const snapshot = () => ({ version: 1, contexts: [...contexts].map(([key, context]) => ({
    key, node: context.node?.slice() ?? null,
    nodes: [...context.nodes.values()].map(layout => ({ path: layout.path.slice(), automatic: layout.automatic,
      fields: layout.fields.map(path => path.slice()), widths: [...layout.widths].map(([key, width]) => ({ path: JSON.parse(key), width })) }))
  })) });
  const trimState = () => {
    while (contexts.size > MAX_CONTEXTS) contexts.delete(contexts.keys().next().value);
    // 同时限制实际缓存与导出状态的总大小；淘汰最早使用的上下文，避免长时间浏览不断累积。
    while (contexts.size && JSON.stringify(snapshot()).length > MAX_STATE_SIZE) contexts.delete(contexts.keys().next().value);
  };
  const changed = () => { trimState(); if (!disposed && typeof onChange === 'function') onChange(); };
  const cancelDrag = () => { stopDrag?.(false); };
  const ownsFocus = control => document.activeElement === control && document.hasFocus?.() !== false;
  const restoreFocus = control => {
    // 仅恢复用户操作前已有的焦点；文档失焦或其它控件已接管焦点时不抢回。
    if (document.hasFocus?.() !== false && (!document.activeElement || document.activeElement === document.body)) control?.focus?.({ preventScroll: true });
  };
  const releaseDisplay = () => {
    // 根容器脱离旧子树后，控制器仍可能持有这几个节点；清空子树并断开引用才能释放正文与展开监听器。
    for (const node of [picker, grid, pagination, notice]) if (node) node.textContent = '';
    picker = grid = pagination = notice = null;
    container.textContent = '';
  };

  function getContext() {
    let context = contexts.get(currentKey);
    if (!context) context = { node: null, nodes: new Map() };
    contexts.delete(currentKey); contexts.set(currentKey, context); return context;
  }

  function renderNotice() {
    notice.textContent = [...notices, `每页最多 ${PAGE_SIZE} 行，最多选择 ${MAX_SELECTED} 列。缺失字段显示 —，空值显示 null。`].join(' ');
  }

  function renderPicker(focus = null) {
    picker.textContent = ''; let focusTarget = null;
    const selected = new Map(active.fields.map(path => [pathKey(path), path]));
    // 所选字段排在前面，且即使本单元格暂时没有此字段，也保留原顺序与取消选择入口。
    const all = new Map([...selected, ...available]); let matches = 0;
    for (const [key, path] of all) {
      const label = labelPath(path);
      if (searchText && !label.toLocaleLowerCase().includes(searchText.toLocaleLowerCase())) continue;
      matches++;
      const item = element('div', 'field-option'); item.setAttribute('data-field-path', key);
      const labelNode = element('label'); const check = element('input'); check.type = 'checkbox'; check.checked = selected.has(key);
      check.setAttribute('aria-label', `显示 ${label}`);
      check.disabled = !check.checked && active.fields.length >= MAX_SELECTED;
      labelNode.appendChild(check); labelNode.appendChild(element('span', '', `${label}${available.has(key) ? '' : '（本单元格缺失）'}`));
      item.appendChild(labelNode);
      check.addEventListener('change', () => {
        if (disposed || check.disabled) return;
        const focus = ownsFocus(check) ? { key, action: 'check' } : null;
        active.automatic = false;
        if (check.checked) { if (!active.fields.some(field => pathKey(field) === key) && active.fields.length < MAX_SELECTED) active.fields.push(path.slice()); }
        else active.fields = active.fields.filter(field => pathKey(field) !== key);
        renderPicker(focus); renderGrid(); changed();
      });
      if (focus?.key === key) focusTarget = check;
      const index = active.fields.findIndex(field => pathKey(field) === key);
      for (const [delta, text, word] of [[-1, '↑', '上移'], [1, '↓', '下移']]) {
        const move = makeButton(text, () => {
          const focus = ownsFocus(move) ? { key, action: delta } : null;
          const next = index + delta;
          [active.fields[index], active.fields[next]] = [active.fields[next], active.fields[index]];
          renderPicker(focus); renderGrid(); changed();
        }, `${word} ${label}`);
        move.disabled = index < 0 || index + delta < 0 || index + delta >= active.fields.length;
        // 到达首尾后同方向按钮不可聚焦，保留同字段的复选框作为可继续操作的退路。
        if (focus?.key === key && focus.action === delta && !move.disabled) focusTarget = move;
        item.appendChild(move);
      }
      picker.appendChild(item);
    }
    if (!matches) picker.appendChild(element('p', '', searchText ? '没有匹配的字段。' : '当前节点没有可选字段。'));
    if (focusTarget) restoreFocus(focusTarget);
  }

  /** 长字符串懒加载，每次只创建一段文本；页边界避开 UTF-16 代理对。 */
  function renderCell(cell, value) {
    const text = cellText(value);
    if (text.length <= 320) { cell.appendChild(element('span', 'field-cell-text', text)); return; }
    const details = element('details', 'field-cell-expand');
    let previewEnd = 160;
    if (/[\uD800-\uDBFF]/.test(text[previewEnd - 1]) && /[\uDC00-\uDFFF]/.test(text[previewEnd])) previewEnd--;
    details.appendChild(element('summary', '', `${text.slice(0, previewEnd)}…（展开，${text.length} 字符）`));
    const content = element('div'); details.appendChild(content); const starts = [0]; let textPage = 0;
    const renderText = () => {
      content.textContent = '';
      const start = starts[textPage]; let end = Math.min(text.length, start + TEXT_CHUNK);
      if (end < text.length && /[\uD800-\uDBFF]/.test(text[end - 1]) && /[\uDC00-\uDFFF]/.test(text[end])) end--;
      content.appendChild(element('pre', 'field-cell-text', text.slice(start, end)));
      const controls = element('div', 'field-text-pagination');
      const previous = makeButton('上一段', () => { textPage--; renderText(); }); previous.disabled = textPage === 0;
      const next = makeButton('下一段', () => { starts[textPage + 1] = end; textPage++; renderText(); }); next.disabled = end >= text.length;
      controls.appendChild(previous); controls.appendChild(element('span', '', `${start + 1}–${end} / ${text.length} 字符`)); controls.appendChild(next);
      content.appendChild(controls);
    };
    details.addEventListener('toggle', () => { if (details.open) renderText(); else content.textContent = ''; });
    cell.appendChild(details);
  }

  function bindResize(handle, key, applyWidth) {
    const setWidth = width => {
      const next = clampWidth(width); active.widths.delete(key); active.widths.set(key, next);
      while (active.widths.size > MAX_FIELDS) active.widths.delete(active.widths.keys().next().value);
      handle.setAttribute('aria-valuenow', String(next)); applyWidth();
    };
    const readWidth = () => active.widths.get(key) ?? DEFAULT_WIDTH;
    handle.addEventListener('pointerdown', event => {
      if (disposed || !view || event.button !== 0) return;
      cancelDrag(); event.preventDefault(); event.stopPropagation();
      const pointerId = event.pointerId; const startX = event.clientX; const startWidth = readWidth();
      const move = event => { if (event.pointerId === pointerId) { event.preventDefault(); setWidth(startWidth + event.clientX - startX); } };
      const finish = (notify = true) => {
        if (stopDrag !== finish) return;
        stopDrag = null;
        view.removeEventListener('pointermove', move); view.removeEventListener('pointerup', end);
        view.removeEventListener('pointercancel', end); view.removeEventListener('blur', blur);
        handle.removeEventListener('lostpointercapture', end);
        if (handle.hasPointerCapture?.(pointerId)) handle.releasePointerCapture(pointerId);
        if (notify && readWidth() !== startWidth) changed();
      };
      const end = event => { if (event.pointerId === pointerId) finish(); };
      const blur = () => finish(); stopDrag = finish;
      view.addEventListener('pointermove', move); view.addEventListener('pointerup', end);
      view.addEventListener('pointercancel', end); view.addEventListener('blur', blur);
      handle.addEventListener('lostpointercapture', end); handle.setPointerCapture?.(pointerId);
    });
    handle.addEventListener('keydown', event => {
      if (disposed || !['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      const before = readWidth(); setWidth(event.key === 'Home' ? DEFAULT_WIDTH : before + (event.key === 'ArrowLeft' ? -16 : 16));
      if (readWidth() !== before) changed();
    });
    handle.addEventListener('dblclick', () => { if (!disposed && readWidth() !== DEFAULT_WIDTH) { setWidth(DEFAULT_WIDTH); changed(); } });
  }

  function renderGrid() {
    cancelDrag(); grid.textContent = ''; pagination.textContent = '';
    const table = element('table', 'field-grid'); table.setAttribute('aria-label', 'JSON 字段表格');
    const group = element('colgroup'); const numberColumn = element('col'); numberColumn.style.width = '48px'; group.appendChild(numberColumn);
    const head = element('thead'); const header = element('tr'); header.appendChild(element('th', '', '#'));
    const columns = active.fields.map(path => {
      const key = pathKey(path); const column = element('col'); group.appendChild(column);
      const th = element('th'); th.setAttribute('data-field-path', key); th.setAttribute('scope', 'col');
      th.appendChild(element('span', '', labelPath(path)));
      const handle = element('span', 'field-column-resize'); handle.tabIndex = 0;
      handle.setAttribute('role', 'separator'); handle.setAttribute('aria-orientation', 'vertical');
      handle.setAttribute('aria-label', `调整 ${labelPath(path)} 列宽`); handle.setAttribute('aria-valuemin', String(MIN_WIDTH));
      handle.setAttribute('aria-valuemax', String(MAX_WIDTH)); handle.setAttribute('aria-valuenow', String(active.widths.get(key) ?? DEFAULT_WIDTH));
      handle.title = '拖动调整列宽；方向键微调；Home 或双击恢复默认';
      th.appendChild(handle); header.appendChild(th); return { path, key, column, handle };
    });
    const applyWidth = () => {
      let total = 48;
      for (const { key, column } of columns) { const width = active.widths.get(key) ?? DEFAULT_WIDTH; column.style.width = `${width}px`; total += width; }
      table.style.width = `${total}px`;
    };
    for (const { key, handle } of columns) bindResize(handle, key, applyWidth);
    applyWidth(); head.appendChild(header); table.appendChild(group); table.appendChild(head);
    const body = element('tbody'); page = Math.min(page, Math.max(0, Math.ceil(rows.length / PAGE_SIZE) - 1));
    const start = page * PAGE_SIZE; const end = Math.min(rows.length, start + PAGE_SIZE);
    for (let index = start; index < end; index++) {
      const row = element('tr'); const rowNumber = element('th', '', String(index + 1)); rowNumber.setAttribute('scope', 'row'); row.appendChild(rowNumber);
      for (const { path } of columns) { const cell = element('td'); renderCell(cell, readPath(rows[index], path)); row.appendChild(cell); }
      body.appendChild(row);
    }
    table.appendChild(body); grid.appendChild(table);
    if (!columns.length) grid.appendChild(element('p', '', '请勾选要显示的字段。'));
    if (!rows.length) grid.appendChild(element('p', '', '当前数组为空。'));
    const previous = makeButton('上一页', () => { page--; renderGrid(); }); previous.disabled = page === 0;
    const next = makeButton('下一页', () => { page++; renderGrid(); }); next.disabled = end >= rows.length;
    pagination.appendChild(previous); pagination.appendChild(element('span', '', `${rows.length ? start + 1 : 0}–${end} / ${rows.length} 行`)); pagination.appendChild(next);
  }

  function render() {
    cancelDrag(); releaseDisplay(); const context = getContext(); const discovery = discoverNodes(currentValue);
    const preferred = discovery.nodes.find(node => pathKey(node.path) === '["channel_values","messages"]') ??
      discovery.nodes.find(node => Array.isArray(node.value)) ?? discovery.nodes[0];
    if (context.node === null) context.node = preferred.path.slice();
    let selected = discovery.nodes.find(node => pathKey(node.path) === pathKey(context.node));
    // 已保存的深层数组可以绕过发现预算直接恢复，但仍使用受限 token 路径与自有属性访问。
    if (!selected) {
      const value = readPath(currentValue, context.node);
      if (Array.isArray(value)) {
        selected = { path: context.node.slice(), value };
        if (discovery.nodes.length >= 64) discovery.nodes.pop(); discovery.nodes.push(selected);
      }
    }
    notices = [];
    if (!selected) { selected = preferred; notices.push('已保存的数组节点在本单元格不存在，暂时显示默认节点；原选择仍保留。'); }
    if (discovery.limited) notices.push('节点扫描有上限：最多 64 个入口、2000 个节点、12 层；每个数组只扫描前 5 项。');
    rows = Array.isArray(selected.value) ? selected.value : [selected.value];
    const scan = discoverFields(rows); available = scan.fields;
    if (scan.limited) notices.push('字段扫描有上限：只检查前 200 行、3000 个节点、12 层和 128 个字段。');
    const key = pathKey(selected.path);
    active = context.nodes.get(key);
    if (!active) active = { path: selected.path.slice(), fields: [], automatic: true, widths: new Map() };
    // 空数组尚未提供字段时等待后续单元格；用户主动清空选择后则不能再自动勾选。
    if (active.automatic && available.size) { active.fields = [...available.values()].slice(0, 8); active.automatic = false; }
    context.nodes.delete(key); context.nodes.set(key, active);
    while (context.nodes.size > MAX_NODE_LAYOUTS) context.nodes.delete(context.nodes.keys().next().value);
    const toolbar = element('div', 'field-table-toolbar');
    const nodeLabel = element('label', '', '数据节点 '); const select = element('select', 'field-node-select'); select.setAttribute('aria-label', '数据节点');
    for (const node of discovery.nodes) {
      const option = element('option', '', `${labelPath(node.path, '$（根节点）')}${Array.isArray(node.value) ? ` · ${node.value.length} 行` : ' · 单行'}`);
      option.value = pathKey(node.path); select.appendChild(option);
    }
    select.value = key;
    select.addEventListener('change', () => {
      if (disposed) return;
      const choice = discovery.nodes.find(node => pathKey(node.path) === select.value); if (!choice) return;
      const refocus = ownsFocus(select);
      context.node = choice.path.slice(); page = 0; const replacement = render();
      if (refocus) restoreFocus(replacement); changed();
    });
    nodeLabel.appendChild(select); toolbar.appendChild(nodeLabel);
    const search = element('input', 'field-search'); search.type = 'search'; search.placeholder = '搜索字段'; search.value = searchText;
    search.setAttribute('aria-label', '搜索字段'); search.addEventListener('input', () => { searchText = search.value.slice(0, 256); renderPicker(); }); toolbar.appendChild(search);
    container.appendChild(toolbar);
    notice = element('p', 'field-table-notice'); notice.setAttribute('role', 'status'); container.appendChild(notice);
    const body = element('div', 'field-table-body'); picker = element('div', 'field-picker'); picker.setAttribute('aria-label', '选择与排列字段');
    grid = element('div', 'field-grid-scroll'); body.appendChild(picker); body.appendChild(grid); container.appendChild(body);
    pagination = element('div', 'field-table-pagination'); container.appendChild(pagination);
    renderNotice(); renderPicker(); renderGrid(); trimState();
    return select;
  }

  return {
    setData(value, contextKey) {
      if (disposed) return;
      cancelDrag(); currentValue = value; hasData = true; page = 0;
      const nextKey = typeof contextKey === 'string' && contextKey.length <= 4096 ? contextKey : '';
      if (nextKey !== currentKey) searchText = ''; currentKey = nextKey; render();
    },
    clear(message = '请选择一个已解码单元格。') {
      cancelDrag(); hasData = false; currentValue = undefined; rows = []; active = null; available = new Map();
      releaseDisplay();
      container.textContent = String(message);
    },
    getState() { trimState(); return snapshot(); },
    setState(state) {
      if (disposed) return;
      cancelDrag(); contexts = new Map();
      // 只从白名单形状复制数据，忽略损坏项；数字列宽和每层条目数量都设硬上限。
      if (state?.version === 1 && Array.isArray(state.contexts)) for (const entry of state.contexts.slice(-MAX_CONTEXTS)) {
        if (!entry || typeof entry.key !== 'string' || entry.key.length > 4096 || !Array.isArray(entry.nodes)) continue;
        const context = { node: validPath(entry.node) ? entry.node.slice() : null, nodes: new Map() };
        for (const node of entry.nodes.slice(-MAX_NODE_LAYOUTS)) {
          if (!node || !validPath(node.path) || !Array.isArray(node.fields)) continue;
          const fields = new Map(); const widths = new Map();
          for (const path of node.fields.slice(0, MAX_SELECTED)) if (validPath(path)) fields.set(pathKey(path), path.slice());
          if (Array.isArray(node.widths)) for (const item of node.widths.slice(-MAX_FIELDS)) {
            if (item && validPath(item.path) && Number.isFinite(item.width)) widths.set(pathKey(item.path), clampWidth(item.width));
          }
          context.nodes.set(pathKey(node.path), { path: node.path.slice(), fields: [...fields.values()], automatic: node.automatic === true, widths });
        }
        contexts.set(entry.key, context);
      }
      trimState(); if (hasData) render();
    },
    dispose() {
      if (disposed) return;
      cancelDrag(); disposed = true; hasData = false; currentValue = undefined; rows = []; active = null;
      available.clear(); contexts.clear(); releaseDisplay();
    }
  };
}
