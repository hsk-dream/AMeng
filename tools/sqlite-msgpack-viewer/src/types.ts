/** 插件主机、数据库工作线程和只读页面之间传递的数据协议。 */
export type DecoderName = 'none' | 'msgpack' | 'langgraph' | 'json' | 'auto';
export interface DecoderRule { database: string; table: string; column: string; decoder: DecoderName; typeColumn?: string; }
export interface TableInfo { name: string; }
export interface ColumnInfo {
  name: string; type: string;
  /** 列配置的方式，与单元格实际解码结果分开；可选字段兼容旧页面状态。 */
  decoder?: DecoderName;
  /** 仅 auto 配置提供，缺省值在分页响应中规范为 type。 */
  typeColumn?: string;
}
export interface CellPreview { text: string; storageClass: string; byteLength?: number; decoded: boolean; error?: string; }
export interface TablePage {
  pageId: string; table: string; offset: number; limit: number; hasNext: boolean;
  columns: ColumnInfo[]; rows: CellPreview[][];
}
export interface CellDetails {
  table: string; column: string; row: number; storageClass: string; byteLength: number;
  decoder: string | null; json: string | null; error?: string;
  rawText: string; hex: string; rawTruncated: boolean;
}
