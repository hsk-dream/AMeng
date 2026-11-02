import { createViewerLayout } from './layout.js';
import { createFieldTable } from './field-table.js';
export { createViewerLayout } from './layout.js';

/**
 * 只读 JSON 树：展开时才创建子节点，每页最多 100 项。
 * 数组分页会替换上一页 DOM，避免长对话的数万项同时占用布局资源。
 */
export function createJsonTree(container, value, { pageSize = 100 } = {}) {
  const document = container.ownerDocument;
  const size = Number.isSafeInteger(pageSize) && pageSize > 0 ? Math.min(pageSize, 100) : 100;
  const element = (tag, text, className = '') => {
    const node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const button = (label, action) => {
    const node = element('button', label);
    node.type = 'button';
    node.addEventListener('click', action);
    return node;
  };
  const createNode = (label, item, expanded = false) => {
    const object = item !== null && typeof item === 'object';
    const longString = typeof item === 'string' && item.length > 4096;
    if (!object && !longString) {
      return element('div', `${label}: ${JSON.stringify(item)}`, 'json-leaf');
    }
    const details = element('details', undefined, 'json-node');
    const count = object ? (Array.isArray(item) ? item.length : Object.keys(item).length) : item.length;
    const description = longString
      ? `${JSON.stringify(item.slice(0, 120))}…（${count.toLocaleString()} 字符）`
      : `${Array.isArray(item) ? '数组' : '对象'}（${count.toLocaleString()} 项）`;
    details.appendChild(element('summary', `${label}: ${description}`));
    let mounted = false;
    const mount = () => {
      if (!details.open || mounted) return;
      mounted = true;
      const children = element(longString ? 'pre' : 'div', undefined, 'json-children');
      details.appendChild(children);
      // 超长消息正文也按页读取展示，全部内容仍可通过“打开完整 JSON”查看。
      const keys = object && !Array.isArray(item) ? Object.keys(item) : null;
      const units = longString ? 16 * 1024 : size;
      let page = 0;
      const pages = Math.max(1, Math.ceil(count / units));
      const nav = element('nav', undefined, 'json-pagination');
      nav.setAttribute('aria-label', `${label} 的分页`);
      const position = element('span');
      const render = () => {
        children.textContent = '';
        let start = page * units;
        let end = Math.min(count, start + units);
        if (longString) {
          // 不拆开 UTF-16 代理对，复制分页文本时仍能还原原字符。
          if (start > 0 && /[\uDC00-\uDFFF]/.test(item[start]) && /[\uD800-\uDBFF]/.test(item[start - 1])) start--;
          if (end < count && /[\uDC00-\uDFFF]/.test(item[end]) && /[\uD800-\uDBFF]/.test(item[end - 1])) end--;
          children.textContent = item.slice(start, end);
        } else {
          for (let index = start; index < end; index++) {
            const key = keys ? keys[index] : index;
            children.appendChild(createNode(keys ? JSON.stringify(key) : `[${key}]`, item[key]));
          }
          if (count === 0) children.textContent = Array.isArray(item) ? '[]' : '{}';
        }
        previous.disabled = page === 0;
        next.disabled = page === pages - 1;
        position.textContent = `${page + 1} / ${pages} 页`;
      };
      const previous = button('上一页', () => { if (page > 0) { page--; render(); } });
      const next = button('下一页', () => { if (page + 1 < pages) { page++; render(); } });
      if (pages > 1) {
        nav.appendChild(previous); nav.appendChild(position); nav.appendChild(next);
        details.appendChild(nav);
      }
      render();
    };
    details.addEventListener('toggle', mount);
    details.open = expanded;
    if (expanded) mount();
    return details;
  };
  container.textContent = '';
  container.appendChild(createNode('JSON', value, true));
}

/** 按请求编号配对响应；数据库身份始终由主机持有，页面只传递页内定位信息。 */
function createRequests(vscode) {
  let sequence = 0;
  const pending = new Map();
  return {
    request(type, args = {}) {
      const id = ++sequence;
      return new Promise((resolve, reject) => {
        pending.set(id, { resolve, reject });
        try { vscode.postMessage({ id, type, ...args }); }
        catch (error) { pending.delete(id); reject(error); }
      });
    },
    receive(message) {
      const call = pending.get(message.id);
      if (!call) return;
      pending.delete(message.id);
      if (message.ok) call.resolve(message.data);
      else call.reject(new Error(typeof message.error === 'string' ? message.error : '请求失败，请刷新重试。'));
    }
  };
}

/** 仅格式化已收到的原始字节预览，不改变字节顺序或从显示文本推测数据。 */
function formatHex(hex) {
  const compact = hex.replace(/\s/g, '');
  if (!/^(?:[\da-f]{2})*$/i.test(compact)) return hex;
  const lines = [];
  for (let offset = 0; offset < compact.length; offset += 32) {
    lines.push(`${(offset / 2).toString(16).padStart(8, '0')}  ${compact.slice(offset, offset + 32).match(/../g).join(' ')}`);
  }
  return lines.join('\n');
}

/** 创建独立只读查看器；传入 DOM/消息边界可测试真实界面的异步竞态。 */
export function createViewer(document, vscode, window) {
  const get = id => document.getElementById(id);
  const rpc = createRequests(vscode);
  const layout = createViewerLayout(document, vscode, window);
  const make = (tag, text, className = '') => {
    const node = document.createElement(tag);
    node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  };
  let table = '';
  let offset = 0;
  let page = null;
  let selected = null;
  let selectedButton = null;
  let details = null;
  let mode = 'main';
  let database = '';
  let detached = false;
  let activeTab = 'json';
  let contextKey = '';
  let detailTitle = '单元格详情';
  let tableGeneration = 0;
  let pageGeneration = 0;
  let detailGeneration = 0;
  const errorText = error => error instanceof Error ? error.message : String(error);
  const status = (id, text, error = false) => {
    get(id).textContent = text;
    get(id).className = error ? 'status error' : 'status';
  };
  const isDetailOwner = () => mode === 'detail' || !detached;
  const viewState = () => ({ activeTab, fields: fieldTable.getState() });
  // 仅当前可见的详情窗口上报偏好；主表分离后仍收取 cell 响应，但不能覆盖子窗口配置。
  const notifyViewState = () => {
    if (isDetailOwner()) vscode.postMessage({ type: 'detailViewState', viewState: viewState() });
  };
  const fieldTable = createFieldTable(get('field-table'), { onChange: notifyViewState });
  const tabNames = ['json', 'raw', 'hex', 'fields'];
  const tab = (name, notify = false) => {
    if (!tabNames.includes(name)) return;
    activeTab = name;
    for (const current of tabNames) {
      get(`panel-${current}`).hidden = current !== name;
      get(`tab-${current}`).setAttribute('aria-selected', String(current === name));
      get(`tab-${current}`).tabIndex = current === name ? 0 : -1;
    }
    if (notify) notifyViewState();
  };
  const restoreViewState = state => {
    if (!state || typeof state !== 'object') return;
    if (state.fields) fieldTable.setState(state.fields);
    if (tabNames.includes(state.activeTab)) tab(state.activeTab);
  };
  for (const name of tabNames) {
    get(`tab-${name}`).addEventListener('click', () => tab(name, true));
    get(`tab-${name}`).addEventListener('keydown', event => {
      let next;
      if (event.key === 'ArrowRight') next = tabNames[(tabNames.indexOf(name) + 1) % tabNames.length];
      if (event.key === 'ArrowLeft') next = tabNames[(tabNames.indexOf(name) + tabNames.length - 1) % tabNames.length];
      if (event.key === 'Home') next = tabNames[0];
      if (event.key === 'End') next = tabNames[tabNames.length - 1];
      if (next) { event.preventDefault(); tab(next, true); get(`tab-${next}`).focus(); }
    });
  }
  const clearDetails = (message = '点击左侧单元格查看完整内容。') => {
    detailGeneration++;
    selected = null;
    details = null;
    if (selectedButton) selectedButton.classList.remove('selected');
    selectedButton = null;
    get('detail-title').textContent = '单元格详情';
    get('detail-meta').textContent = '';
    get('json-tree').textContent = '';
    get('raw-text').textContent = '';
    get('hex-text').textContent = '';
    get('raw-notice').textContent = '';
    get('open-json').disabled = true;
    get('copy-json').disabled = true;
    status('detail-status', message);
    // 清空数据不重置用户选择的标签和字段配置，刷新、换行后可以继续同一种阅读方式。
    if (isDetailOwner()) fieldTable.clear(message);
  };
  const renderDetails = result => {
    get('detail-title').textContent = detailTitle;
    get('detail-meta').textContent = `${result.storageClass.toUpperCase()} · ${result.byteLength.toLocaleString()} 字节 · ${result.decoder || '原始显示'}`;
    get('raw-text').textContent = result.rawText;
    get('hex-text').textContent = formatHex(result.hex);
    get('raw-notice').textContent = result.rawTruncated
      ? '原始文本和 Hex 仅显示有界前缀；解码结果只会使用完整值，不会解码截断的数据。'
      : '解码仅用于展示，不修改记录内容。';
    if (result.json !== null) {
      try {
        const value = JSON.parse(result.json);
        createJsonTree(get('json-tree'), value);
        fieldTable.setData(value, contextKey);
        get('open-json').disabled = false;
        get('copy-json').disabled = false;
        status('detail-status', '解码结果 · 只读。可展开 JSON 或在字段表格中比较消息。');
      } catch (error) {
        details = null;
        fieldTable.clear('无法显示 JSON。可查看原始文本或 Hex。');
        status('detail-status', `无法显示 JSON：${errorText(error)}。可查看原始文本或 Hex。`, true);
      }
    } else {
      const message = result.error || '此列尚未解码。点击列头“解码方式”选择 MessagePack、LangGraph 或 JSON。';
      get('json-tree').textContent = message;
      fieldTable.clear(message);
      status('detail-status', result.error ? `${result.error}。原始数据仍可查看。` : '正在显示原始数据。', !!result.error);
    }
  };
  const applyDetailMode = () => {
    document.body.classList.remove('details-only');
    document.body.classList.remove('main-detached');
    if (mode === 'detail') document.body.classList.add('details-only');
    else if (detached) document.body.classList.add('main-detached');
    get('table-area').hidden = mode === 'detail';
    get('detail-area').hidden = mode === 'main' && detached;
    get('pane-splitter').hidden = mode === 'detail' || detached;
    get('detail-toggle').textContent = mode === 'detail' ? '嵌回主窗口' : '弹出详情';
    layout.setSplitEnabled(mode === 'main' && !detached);
  };
  const setPaging = loading => {
    get('previous').disabled = loading || !page || offset === 0;
    get('next').disabled = loading || !page?.hasNext;
    get('refresh').disabled = loading;
  };
  const inspect = async (rowIndex, column, button) => {
    if (!page) return;
    clearDetails('正在读取单元格…');
    const currentPage = page;
    const generation = detailGeneration;
    selected = { pageId: currentPage.pageId, rowIndex, column };
    const identity = selected;
    selectedButton = button;
    button.classList.add('selected');
    detailTitle = `${column} · 第 ${currentPage.offset + rowIndex + 1} 行`;
    contextKey = JSON.stringify([database, currentPage.table, column]);
    get('detail-title').textContent = detailTitle;
    try {
      const result = await rpc.request('cell', identity);
      // 单元格、表、页、数据库或解码配置变化后，旧响应不得覆盖当前详情。
      if (generation !== detailGeneration || page !== currentPage || selected !== identity) return;
      details = result;
      if (isDetailOwner()) renderDetails(result);
    } catch (error) {
      if (generation !== detailGeneration || page !== currentPage) return;
      status('detail-status', errorText(error), true);
    }
  };
  const renderGrid = current => {
    const grid = get('grid');
    grid.textContent = '';
    const tableElement = make('table', undefined, 'data-table');
    const head = make('thead');
    const header = make('tr');
    const columnHeaders = [];
    const rowHeading = make('th', '行', 'row-number');
    rowHeading.setAttribute('scope', 'col'); header.appendChild(rowHeading);
    for (const column of current.columns) {
      const th = make('th'); th.setAttribute('scope', 'col');
      columnHeaders.push(th);
      th.appendChild(make('div', column.name, 'column-name'));
      th.appendChild(make('span', column.type || '未声明类型', 'column-type'));
      // 标题展示整列的配置；auto 某一行解析成 MessagePack 也不能冒充整列规则。
      const decoderLabel = column.decoder === 'auto' ? `自动（${column.typeColumn || 'type'}）`
        : { msgpack: 'MessagePack', langgraph: 'LangGraph', json: 'JSON', none: '不解码' }[column.decoder] || '不解码';
      const configure = make('button', `解码方式：${decoderLabel}`, 'configure-button');
      configure.type = 'button';
      configure.setAttribute('aria-label', `设置 ${column.name} 列的解码方式，当前为${decoderLabel}`);
      configure.title = '选择此列使用的解码器；设置按数据库和表分别保存';
      configure.addEventListener('click', async () => {
        configure.disabled = true;
        const generation = pageGeneration;
        try {
          await rpc.request('configure', { table: current.table, column: column.name });
        } catch (error) {
          if (generation === pageGeneration) status('page-status', errorText(error), true);
        } finally {
          configure.disabled = false;
        }
      });
      th.appendChild(configure); header.appendChild(th);
    }
    head.appendChild(header); tableElement.appendChild(head);
    const body = make('tbody');
    for (let rowIndex = 0; rowIndex < current.rows.length; rowIndex++) {
      const tr = make('tr');
      const number = make('th', String(current.offset + rowIndex + 1), 'row-number');
      number.setAttribute('scope', 'row'); tr.appendChild(number);
      for (let index = 0; index < current.columns.length; index++) {
        const column = current.columns[index];
        const value = current.rows[rowIndex][index];
        const td = make('td');
        const button = make('button', undefined, 'cell-button');
        button.type = 'button';
        // 数据库内容只进入 textContent，既保留原始字符，也避免执行 HTML。
        button.appendChild(make('span', value.text.slice(0, 512), 'cell-preview'));
        if (value.decoded || value.error) button.appendChild(make('span', value.error ? '解码失败' : '已解码', value.error ? 'badge badge-error' : 'badge'));
        button.title = value.error || value.text.slice(0, 512);
        button.setAttribute('aria-label', `查看 ${column.name}，第 ${current.offset + rowIndex + 1} 行`);
        button.addEventListener('click', () => { void inspect(rowIndex, column.name, button); });
        td.appendChild(button); tr.appendChild(td);
      }
      body.appendChild(tr);
    }
    tableElement.appendChild(body);
    layout.bindColumns(tableElement, columnHeaders, current.table, current.columns);
    grid.appendChild(tableElement);
  };
  const loadPage = async (nextTable, nextOffset) => {
    const generation = ++pageGeneration;
    table = nextTable;
    offset = nextOffset;
    page = null;
    layout.clearColumns();
    clearDetails();
    get('grid').textContent = '正在加载表数据…';
    status('page-status', '正在读取表数据…');
    get('page-position').textContent = '';
    setPaging(true);
    try {
      const result = await rpc.request('page', { table, offset, limit: 50 });
      if (generation !== pageGeneration) return;
      page = result;
      offset = result.offset;
      renderGrid(result);
      get('page-position').textContent = result.rows.length
        ? `第 ${offset + 1}–${offset + result.rows.length} 行 · 每页 50 行`
        : '没有数据';
      status('page-status', result.rows.length ? '点击单元格查看详情；点击列头“解码方式”选择解码器。' : '当前表为空。');
    } catch (error) {
      if (generation !== pageGeneration) return;
      get('grid').textContent = '数据加载失败。';
      status('page-status', errorText(error), true);
    } finally {
      if (generation === pageGeneration) setPaging(false);
    }
  };
  const loadTables = async () => {
    const generation = ++tableGeneration;
    ++pageGeneration;
    page = null;
    layout.clearColumns();
    clearDetails();
    setPaging(true);
    get('table-select').disabled = true;
    get('grid').textContent = '正在读取数据库表…';
    try {
      const tables = await rpc.request('tables');
      if (generation !== tableGeneration) return;
      const select = get('table-select'); select.textContent = '';
      for (const item of tables) {
        const option = make('option', item.name); option.value = item.name;
        select.appendChild(option);
      }
      if (!tables.length) {
        table = ''; get('grid').textContent = '数据库中没有可查看的表。';
        status('page-status', '数据库为空。'); setPaging(false); return;
      }
      const preferred = tables.some(item => item.name === table) ? table
        : tables.some(item => item.name === 'checkpoints') ? 'checkpoints' : tables[0].name;
      select.value = preferred;
      select.disabled = false;
      await loadPage(preferred, 0);
    } catch (error) {
      if (generation !== tableGeneration) return;
      status('page-status', errorText(error), true);
      get('grid').textContent = '无法读取数据库。'; setPaging(false);
    }
  };
  const jsonAction = async type => {
    if (!isDetailOwner() || !selected || !details || details.json === null) return;
    const identity = selected;
    const generation = detailGeneration;
    get('open-json').disabled = true; get('copy-json').disabled = true;
    try {
      await rpc.request(type, identity);
      if (generation === detailGeneration) status('detail-status', type === 'copyJson' ? '完整 JSON 已复制。' : '已在编辑器中打开完整 JSON。');
    } catch (error) {
      if (generation === detailGeneration) status('detail-status', errorText(error), true);
    } finally {
      if (generation === detailGeneration && details && details.json !== null) {
        get('open-json').disabled = false; get('copy-json').disabled = false;
      }
    }
  };
  get('table-select').addEventListener('change', () => { void loadPage(get('table-select').value, 0); });
  get('refresh').addEventListener('click', () => { void loadTables(); });
  get('previous').addEventListener('click', () => { if (page && offset > 0) void loadPage(table, Math.max(0, offset - 50)); });
  get('next').addEventListener('click', () => { if (page?.hasNext) void loadPage(table, offset + 50); });
  get('open-json').addEventListener('click', () => { void jsonAction('openJson'); });
  get('copy-json').addEventListener('click', () => { void jsonAction('copyJson'); });
  get('detail-toggle').addEventListener('click', async () => {
    if (!isDetailOwner()) return;
    get('detail-toggle').disabled = true;
    try {
      await rpc.request(mode === 'detail' ? 'dockDetails' : 'detachDetails', { viewState: viewState() });
    } catch (error) {
      status('detail-status', errorText(error), true);
    } finally {
      get('detail-toggle').disabled = false;
    }
  });
  window.addEventListener('message', event => {
    const message = event.data;
    if (!message || typeof message !== 'object') return;
    if (message.type === 'init') {
      mode = message.mode === 'detail' ? 'detail' : 'main';
      database = message.database;
      layout.setDatabase(database);
      get('file-name').textContent = message.fileName;
      get('database-path').textContent = database;
      applyDetailMode();
      restoreViewState(message.viewState);
      // 子窗口只接受主机同步的详情，不创建自己的数据库表/页请求。
      if (mode === 'main') { table = ''; void loadTables(); }
      else clearDetails('在主窗口选择单元格，这里会同步显示详情。');
    } else if (message.type === 'detailUpdate' && mode === 'detail') {
      clearDetails('在主窗口选择单元格，这里会同步显示详情。');
      restoreViewState(message.viewState);
      contextKey = message.contextKey || '';
      detailTitle = message.title || '单元格详情';
      get('detail-title').textContent = detailTitle;
      selected = message.identity;
      details = message.details;
      if (details && selected) renderDetails(details);
    } else if (message.type === 'detailMode' && mode === 'main') {
      detached = message.detached === true;
      applyDetailMode();
      // 嵌回时先采用子窗口的最新偏好，再用主表保存的当前单元格重建详情。
      if (!detached) {
        restoreViewState(message.viewState);
        if (details && selected) renderDetails(details);
        else fieldTable.clear('点击左侧单元格查看完整内容。');
      }
    } else if (message.type === 'configurationChanged' && mode === 'main') {
      const reload = table ? loadPage(table, offset) : Promise.resolve(clearDetails());
      const generation = pageGeneration;
      // 主机应用配置失败时保留明确提示；正常的重载状态不能把错误覆盖掉。
      if (message.error) void reload.then(() => {
        if (generation === pageGeneration) status('page-status', `解码配置更新失败：${message.error}`, true);
      });
    } else rpc.receive(message);
  });
  window.addEventListener('pagehide', () => fieldTable.dispose());
  clearDetails(); tab(activeTab); setPaging(true);
  vscode.postMessage({ type: 'ready' });
}

// Node 单元测试导入模块时不启动页面；正式 Webview 由外部 bundle 启动。
if (typeof document !== 'undefined' && typeof acquireVsCodeApi === 'function') {
  createViewer(document, acquireVsCodeApi(), window);
}
