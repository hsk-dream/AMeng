const MIN_COLUMN = 96;
const MAX_COLUMN = 1600;
const ROW_WIDTH = 48;
const SPLITTER_WIDTH = 6;
const MIN_PANE = 240;
const DEFAULT_RATIO = 0.54;
const NARROW_WIDTH = 720;
const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const columnDefault = column => /BLOB/i.test(column.type) ? 320 : /INT|REAL|FLOAT|DOUBLE|NUMERIC/i.test(column.type) ? 140 : 220;

/** 布局只保存在当前 Webview 状态中；没有数据库正文，也不修改 VS Code 设置。 */
export function createViewerLayout(document, vscode, window) {
  const workspace = document.getElementById('workspace');
  const splitter = document.getElementById('pane-splitter');
  let database = '';
  let splitRatio = DEFAULT_RATIO;
  let splitEnabled = true;
  let widths = new Map();
  let columnBindings = [];
  let stopDrag = null;
  const persist = () => {
    if (!database) return;
    const previous = vscode.getState?.();
    vscode.setState?.({ ...(previous && typeof previous === 'object' ? previous : {}),
      sqliteMsgpackLayout: { database, splitRatio, columns: [...widths].map(([table, columns]) => [table, [...columns]]) } });
  };
  const paneBounds = () => {
    const available = Math.max(1, workspace.getBoundingClientRect().width - SPLITTER_WIDTH);
    const minimum = Math.min(MIN_PANE / available, 0.5);
    return { available, minimum, maximum: 1 - minimum };
  };
  const applySplit = () => {
    const { minimum, maximum } = paneBounds();
    const effective = clamp(splitRatio, minimum, maximum);
    // 通过 CSS 变量赋值，窄屏媒体查询仍可切回上下布局，不被内联 grid-template 覆盖。
    workspace.style.setProperty('--table-fr', `${effective}fr`);
    workspace.style.setProperty('--detail-fr', `${1 - effective}fr`);
    splitter.setAttribute('aria-valuemin', String(Math.round(minimum * 100)));
    splitter.setAttribute('aria-valuemax', String(Math.round(maximum * 100)));
    splitter.setAttribute('aria-valuenow', String(Math.round(effective * 100)));
    const narrow = !splitEnabled || window.innerWidth <= NARROW_WIDTH;
    splitter.tabIndex = narrow ? -1 : 0;
    splitter.setAttribute('aria-disabled', String(narrow));
  };

  /** 指针捕获和 window 监听共同覆盖拖出手柄、取消及窗口失焦；结束时统一解绑。 */
  const bindResize = (handle, { read, write, reset, step, enabled = () => true }) => {
    const pointerdown = event => {
      if (event.button !== 0 || !enabled()) return;
      event.preventDefault(); event.stopPropagation();
      stopDrag?.();
      const pointerId = event.pointerId;
      const startX = event.clientX;
      const start = read();
      const move = event => {
        if (event.pointerId !== pointerId) return;
        event.preventDefault();
        write(start, event.clientX - startX);
      };
      const finish = () => {
        if (stopDrag !== finish) return;
        stopDrag = null;
        window.removeEventListener('pointermove', move);
        window.removeEventListener('pointerup', end);
        window.removeEventListener('pointercancel', end);
        window.removeEventListener('blur', finish);
        handle.removeEventListener('lostpointercapture', end);
        if (handle.hasPointerCapture?.(pointerId)) handle.releasePointerCapture(pointerId);
        document.body.classList.remove('is-resizing');
        persist();
      };
      const end = event => { if (event.pointerId === pointerId) finish(); };
      stopDrag = finish;
      document.body.classList.add('is-resizing');
      window.addEventListener('pointermove', move);
      window.addEventListener('pointerup', end);
      window.addEventListener('pointercancel', end);
      window.addEventListener('blur', finish);
      handle.addEventListener('lostpointercapture', end);
      handle.setPointerCapture?.(pointerId);
    };
    const keydown = event => {
      if (!enabled() || !['ArrowLeft', 'ArrowRight', 'Home'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      if (event.key === 'Home') reset();
      else write(read(), event.key === 'ArrowLeft' ? -step() : step());
      persist();
    };
    const doubleclick = event => {
      if (!enabled()) return;
      event.preventDefault(); event.stopPropagation(); reset(); persist();
    };
    handle.addEventListener('pointerdown', pointerdown);
    handle.addEventListener('keydown', keydown);
    handle.addEventListener('dblclick', doubleclick);
    return () => {
      stopDrag?.();
      handle.removeEventListener('pointerdown', pointerdown);
      handle.removeEventListener('keydown', keydown);
      handle.removeEventListener('dblclick', doubleclick);
    };
  };

  bindResize(splitter, {
    read: () => { const bounds = paneBounds(); return { ratio: clamp(splitRatio, bounds.minimum, bounds.maximum), ...bounds }; },
    write: (start, delta) => { splitRatio = clamp(start.ratio + delta / start.available, start.minimum, start.maximum); applySplit(); },
    reset: () => { splitRatio = DEFAULT_RATIO; applySplit(); },
    step: () => paneBounds().available * 0.02,
    enabled: () => splitEnabled && window.innerWidth > NARROW_WIDTH
  });
  window.addEventListener('resize', () => { stopDrag?.(); applySplit(); });
  window.addEventListener('pagehide', () => stopDrag?.());
  applySplit();

  const clearColumns = () => { for (const dispose of columnBindings) dispose(); columnBindings = []; };
  return {
    clearColumns,
    setSplitEnabled(value) {
      // 分离详情时停掉拖动，不用隐藏后的尺寸重算保存比例；嵌回后继续使用原比例。
      stopDrag?.();
      splitEnabled = value;
      applySplit();
    },
    setDatabase(value) {
      clearColumns();
      database = value;
      splitRatio = DEFAULT_RATIO;
      widths = new Map();
      const stored = vscode.getState?.()?.sqliteMsgpackLayout;
      if (stored?.database === database) {
        if (Number.isFinite(stored.splitRatio)) splitRatio = clamp(stored.splitRatio, 0, 1);
        // 旧状态或损坏状态不能注入样式；只接收有界的数值和表/列名称。
        if (Array.isArray(stored.columns)) for (const entry of stored.columns.slice(0, 64)) {
          if (!Array.isArray(entry) || typeof entry[0] !== 'string' || !Array.isArray(entry[1])) continue;
          const columns = new Map();
          for (const column of entry[1].slice(0, 128)) {
            if (Array.isArray(column) && typeof column[0] === 'string' && Number.isFinite(column[1])) columns.set(column[0], clamp(column[1], MIN_COLUMN, MAX_COLUMN));
          }
          widths.set(entry[0], columns);
        }
      }
      applySplit();
    },
    bindColumns(table, headers, tableName, columns) {
      clearColumns();
      if (!widths.has(tableName)) {
        if (widths.size >= 64) widths.delete(widths.keys().next().value);
        widths.set(tableName, new Map());
      }
      const saved = widths.get(tableName);
      const current = columns.map(column => saved.get(column.name) ?? columnDefault(column));
      const group = document.createElement('colgroup');
      const rowColumn = document.createElement('col'); rowColumn.style.width = `${ROW_WIDTH}px`; group.appendChild(rowColumn);
      const dataColumns = columns.map(() => { const col = document.createElement('col'); group.appendChild(col); return col; });
      table.insertBefore(group, table.firstChild);
      const apply = index => {
        dataColumns[index].style.width = `${current[index]}px`;
        // 固定总宽度避免 table 自动分配剩余空间，从而拖一列时挤动其他列。
        table.style.width = `${ROW_WIDTH + current.reduce((sum, width) => sum + width, 0)}px`;
      };
      columns.forEach((column, index) => {
        const handle = document.createElement('span');
        handle.className = 'column-resize-handle'; handle.tabIndex = 0;
        handle.setAttribute('role', 'separator'); handle.setAttribute('aria-orientation', 'vertical');
        handle.setAttribute('aria-label', `调整 ${column.name} 列宽`);
        handle.setAttribute('aria-valuemin', String(MIN_COLUMN)); handle.setAttribute('aria-valuemax', String(MAX_COLUMN));
        handle.setAttribute('aria-valuenow', String(current[index]));
        handle.title = '左右拖动调整列宽；双击恢复默认；方向键微调';
        headers[index].appendChild(handle);
        const change = value => {
          current[index] = Math.round(clamp(value, MIN_COLUMN, MAX_COLUMN));
          saved.set(column.name, current[index]);
          handle.setAttribute('aria-valuenow', String(current[index])); apply(index);
        };
        apply(index);
        columnBindings.push(bindResize(handle, { read: () => current[index], write: (start, delta) => change(start + delta), reset: () => change(columnDefault(column)), step: () => 16 }));
      });
    }
  };
}
