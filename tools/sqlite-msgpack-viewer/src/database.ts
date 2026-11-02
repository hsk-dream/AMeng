import { DatabaseSync, type SQLInputValue, type SQLOutputValue } from 'node:sqlite';
import { randomUUID } from 'node:crypto';
import { statSync } from 'node:fs';
import { resolve } from 'node:path';
import { decodeColumnValue, resolveColumnDecoder, resolveColumnRule } from './column-decoders.js';
import type { CellDetails, CellPreview, ColumnInfo, DecoderRule, TableInfo, TablePage } from './types';

const MAX_COLUMNS = 128;
const MAX_CELL_BYTES = 16 * 1024 * 1024;
const PAGE_BYTES = 1024 * 1024;
const RAW_BYTES = 4096;
const MAX_JSON_BYTES = 4 * 1024 * 1024;
type Row = Record<string, SQLOutputValue>;
interface Schema { table: string; columns: ColumnInfo[]; keys: string[]; rowid: string | null; }
interface PageIdentity { id: string; schema: Schema; keys: SQLInputValue[][]; }

/** 标识符只来自已检查的 SQLite 元数据；双引号转义同时支持 Unicode 和引号名称。 */
function quote(identifier: string): string { return `"${identifier.replace(/"/g, '""')}"`; }
function message(error: unknown): string { return error instanceof Error ? error.message : String(error); }
function bytes(value: SQLOutputValue): Buffer {
  return value instanceof Uint8Array ? Buffer.from(value.buffer, value.byteOffset, value.byteLength)
    : Buffer.from(value === null ? '' : String(value), 'utf8');
}

/** 在专用 worker 内使用同步连接；公开 API 只提供固定查询，绝不接受任意 SQL。 */
export class SqliteReader {
  #db: DatabaseSync;
  #path: string;
  #rules: DecoderRule[];
  #page: PageIdentity | undefined;
  #closed = false;
  #textEncoding = 'utf-8';

  constructor(databasePath: string, rules: DecoderRule[]) {
    this.#path = resolve(databasePath);
    // 只接受已有普通文件；读写连接允许 SQLite 在最后正常关闭时合并并清理 WAL。
    // 公开方法仍只执行固定读取查询，不改变记录或日志模式，也不手工删除辅助文件。
    if (!statSync(this.#path).isFile()) throw new Error('数据库路径必须是已有普通文件');
    this.#rules = rules.map(rule => ({ ...rule }));
    this.#db = new DatabaseSync(this.#path, { readOnly: false, allowExtension: false });
    try {
      this.#db.exec('PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=1000;');
      // CAST(TEXT AS BLOB) 使用数据库编码；只读查询编码，保留 SQLite 原字节用于长度和 hex。
      const encoding = String(this.#all('PRAGMA encoding')[0]?.encoding).toLowerCase();
      if (!['utf-8', 'utf-16le', 'utf-16be'].includes(encoding)) throw new Error(`不支持的 SQLite 文本编码：${encoding}`);
      this.#textEncoding = encoding;
    } catch (error) { this.#db.close(); throw error; }
  }

  /** 原始预览允许末尾截断；完整 JSON 文本严格校验编码，且不吞掉正文开头的 BOM。 */
  #text(data: Uint8Array, fatal = false): string {
    return new TextDecoder(this.#textEncoding, { fatal, ignoreBOM: true }).decode(data);
  }

  #decoderInput(data: Buffer, storageClass: string, decoder: string): Buffer {
    // JSON 解码器的输入协议是 UTF-8；MessagePack/BLOB 不能按数据库文本编码改写。
    return storageClass === 'text' && decoder === 'json' ? Buffer.from(this.#text(data, true), 'utf8') : data;
  }

  #assertOpen(): void { if (this.#closed) throw new Error('数据库连接已关闭'); }
  #all(sql: string, parameters: SQLInputValue[] = []): Row[] {
    this.#assertOpen();
    const statement = this.#db.prepare(sql);
    // 所有 SQLite 整数用 bigint 读取，防止 checkpoint ID 等大整数静默丢失精度。
    statement.setReadBigInts(true);
    return statement.all(...parameters);
  }

  listTables(): TableInfo[] {
    // table_list 的 type 可区分普通表、虚拟表和 shadow 表；不执行视图定义。
    return this.#all("SELECT name FROM pragma_table_list WHERE schema = 'main' AND type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name")
      .map(row => ({ name: String(row.name) }));
  }

  setRules(rules: DecoderRule[]): void {
    this.#assertOpen();
    this.#rules = rules.map(rule => ({ ...rule }));
    this.#page = undefined;
  }

  #schema(table: string): Schema {
    if (typeof table !== 'string' || !this.listTables().some(item => item.name === table)) throw new Error('未知或不支持的表');
    const metadata = this.#all("SELECT name, type, pk FROM pragma_table_xinfo(?, 'main') WHERE hidden <> 1 ORDER BY cid", [table]);
    if (metadata.length > MAX_COLUMNS) throw new Error(`表的列数超过 ${MAX_COLUMNS} 列限制`);
    const columns = metadata.map(column => ({ name: String(column.name), type: String(column.type) }));
    const withoutRowid = this.#all("SELECT wr FROM pragma_table_list WHERE schema = 'main' AND name = ?", [table])[0]?.wr === 1n;
    const names = new Set(columns.map(column => column.name.toLowerCase()));
    const rowid = withoutRowid ? null : ['_rowid_', 'rowid', 'oid'].find(name => !names.has(name)) ?? null;
    const keys = metadata.filter(column => Number(column.pk) > 0).sort((a, b) => Number(a.pk) - Number(b.pk)).map(column => String(column.name));
    if (!rowid && !keys.length) throw new Error('此表没有可安全定位记录的 rowid 或主键');
    return { table, columns, rowid, keys };
  }

  /** SQL 层先截取 BLOB/TEXT，避免把完整大字段传进网格进程。 */
  #projection(schema: Schema, cap: number, fullColumn = -1): string[] {
    return schema.columns.flatMap((column, index) => {
      const field = quote(column.name);
      const size = `length(CAST(${field} AS BLOB))`;
      const bound = index === fullColumn ? MAX_CELL_BYTES : cap;
      // 超大详情仍取 4096 字节原始预览，但不会冒充完整解码源。
      const preview = index === fullColumn ? `CASE WHEN ${size} <= ${bound} THEN CAST(${field} AS BLOB) ELSE substr(CAST(${field} AS BLOB),1,${RAW_BYTES}) END`
        : `substr(CAST(${field} AS BLOB),1,${bound})`;
      return [`typeof(${field}) AS t${index}`, `${size} AS l${index}`,
        `CASE WHEN typeof(${field}) IN ('text','blob') THEN ${preview} ELSE ${field} END AS v${index}`];
    });
  }

  #context(row: Row, schema: Schema): Record<string, SQLOutputValue> {
    const context = Object.create(null) as Record<string, SQLOutputValue>;
    schema.columns.forEach((column, index) => {
      const value = row[`v${index}`];
      // auto 必须看到原始 type 文本；截断的上下文不可当作有效格式标签。
      const complete = Number(row[`l${index}`] ?? 0) <= bytes(value).length;
      context[column.name] = row[`t${index}`] === 'text' ? (complete ? this.#text(bytes(value)) : null) : value;
    });
    return context;
  }

  readPage(table: string, offset = 0, limit = 50): TablePage {
    this.#assertOpen(); this.#page = undefined;
    if (!Number.isSafeInteger(offset) || offset < 0) throw new Error('分页偏移 offset 必须是非负安全整数');
    if (!Number.isSafeInteger(limit) || limit < 1) throw new Error('分页 limit 必须是正整数');
    limit = Math.min(limit, 100);
    const schema = this.#schema(table);
    const cap = Math.max(1, Math.min(64 * 1024, Math.floor(PAGE_BYTES / ((limit + 1) * schema.columns.length))));
    const identityNames = schema.rowid ? [schema.rowid] : schema.keys;
    const projection = this.#projection(schema, cap);
    identityNames.forEach((name, index) => {
      const field = quote(name);
      // 主键也可能是大 BLOB；拒绝这种定位而不是无界读取或截断后误匹配。
      projection.push(`CASE WHEN length(CAST(${field} AS BLOB)) <= ${cap} THEN ${field} ELSE NULL END AS k${index}`);
    });
    const order = identityNames.map(quote).join(', ');
    const source = this.#all(`SELECT ${projection.join(', ')} FROM ${quote(table)} ORDER BY ${order} LIMIT ? OFFSET ?`, [limit + 1, offset]);
    const visible = source.slice(0, limit);
    const keys = visible.map(row => identityNames.map((_, index) => {
      const value = row[`k${index}`];
      if (value === null) throw new Error('记录定位键为空或超过当前页字节预算；无法安全查看此页');
      return value;
    }));
    let decodeBudget = PAGE_BYTES;
    const rows = visible.map(row => {
      const context = this.#context(row, schema);
      return schema.columns.map((column, index): CellPreview => {
        const storageClass = String(row[`t${index}`]);
        const data = bytes(row[`v${index}`]);
        const byteLength = Number(row[`l${index}`] ?? 0);
        const truncated = (storageClass === 'blob' || storageClass === 'text') && data.length < byteLength;
        const scalar = row[`v${index}`];
        const text = storageClass === 'blob' ? `BLOB (${byteLength} bytes) ${data.subarray(0, 32).toString('hex')}`
          : storageClass === 'null' ? 'NULL' : (storageClass === 'text' ? this.#text(data) : String(scalar));
        const cell: CellPreview = { text: `${text.slice(0, 2048)}${truncated || text.length > 2048 ? '…' : ''}`, storageClass, byteLength, decoded: false };
        try {
          const decoder = resolveColumnDecoder(this.#rules, { database: this.#path, table, column: column.name, row: context });
          if (decoder && (storageClass === 'blob' || storageClass === 'text') && !truncated && data.length <= decodeBudget) {
            const source = this.#decoderInput(data, storageClass, decoder);
            // UTF-16 转为 UTF-8 后可能变大，因此解码预算按实际交给解码器的字节扣减。
            if (source.length <= decodeBudget) {
              decodeBudget -= source.length;
              cell.text = decodeColumnValue(source, decoder).summary; cell.decoded = true;
            }
          }
        } catch (error) { cell.error = message(error); }
        return cell;
      });
    });
    // 元信息只取配置规则，空表和混合格式页也能稳定显示 auto；不改动内部定位 schema。
    const columns = schema.columns.map((column): ColumnInfo => {
      const rule = resolveColumnRule(this.#rules, { database: this.#path, table, column: column.name });
      return { ...column, decoder: rule?.decoder ?? 'none',
        ...(rule?.decoder === 'auto' ? { typeColumn: rule.typeColumn || 'type' } : {}) };
    });
    const pageId = randomUUID();
    this.#page = { id: pageId, schema, keys };
    return { pageId, table, offset, limit, hasNext: source.length > limit, columns, rows };
  }

  inspectCell(pageId: string, rowIndex: number, column: string): CellDetails {
    this.#assertOpen();
    const page = this.#page;
    if (!page || page.id !== pageId) throw new Error('页面身份已失效，请刷新页面');
    if (!Number.isSafeInteger(rowIndex) || rowIndex < 0 || rowIndex >= page.keys.length) throw new Error('无效的行索引');
    const { schema } = page;
    const columnIndex = schema.columns.findIndex(item => item.name === column);
    if (columnIndex < 0) throw new Error('未知列');
    const identityNames = schema.rowid ? [schema.rowid] : schema.keys;
    const where = identityNames.map(name => `${quote(name)} IS ?`).join(' AND ');
    const cap = Math.max(1, Math.floor(PAGE_BYTES / schema.columns.length));
    // 元信息、大小限制和内容在同一 SELECT 中读取，避免检查与回读之间的大小竞态。
    const found = this.#all(`SELECT ${this.#projection(schema, cap, columnIndex).join(', ')} FROM ${quote(schema.table)} WHERE ${where} LIMIT 2`, page.keys[rowIndex]);
    if (found.length !== 1) throw new Error('记录已删除或定位不唯一，请刷新页面');
    const row = found[0];
    const storageClass = String(row[`t${columnIndex}`]);
    const data = bytes(row[`v${columnIndex}`]);
    const byteLength = Number(row[`l${columnIndex}`] ?? 0);
    const raw = data.subarray(0, RAW_BYTES);
    const details: CellDetails = { table: schema.table, column, row: rowIndex, storageClass, byteLength,
      decoder: null, json: null, rawText: storageClass === 'null' ? 'NULL' : storageClass === 'text' ? this.#text(raw) : raw.toString('utf8'),
      hex: raw.toString('hex'), rawTruncated: byteLength > RAW_BYTES };
    try {
      // 数字和 NULL 没有序列化字节源，规则命中也不把它们标记为已选择解码器。
      if (storageClass === 'text' || storageClass === 'blob') {
        details.decoder = resolveColumnDecoder(this.#rules, { database: this.#path, table: schema.table, column, row: this.#context(row, schema) });
      }
      if (byteLength > MAX_CELL_BYTES) throw new Error('值超过 16 MiB 完整读取上限，保留原始预览');
      if (details.decoder && (storageClass === 'text' || storageClass === 'blob')) {
        const decoded = decodeColumnValue(this.#decoderInput(data, storageClass, details.decoder), details.decoder);
        if (Buffer.byteLength(decoded.json, 'utf8') > MAX_JSON_BYTES) throw new Error('JSON 输出超过 4 MiB 上限，保留原始预览');
        details.json = decoded.json;
      }
    } catch (error) { details.error = message(error); }
    return details;
  }

  close(): void {
    if (this.#closed) return;
    this.#page = undefined; this.#closed = true; this.#db.close();
  }
}
