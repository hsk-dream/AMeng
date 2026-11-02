import type { DecoderRule } from './types';

const decoders = new Set(['none', 'msgpack', 'langgraph', 'json', 'auto']);

/** 设置文件也可以手写，因此运行时校验规则，避免错误规则意外匹配所有列。 */
export function normalizeRules(value: unknown): DecoderRule[] {
  if (!Array.isArray(value) || value.length > 128) throw new Error('列解码配置必须是最多 128 条规则的数组。');
  return value.map((input, index) => {
    if (!input || typeof input !== 'object') throw new Error(`第 ${index + 1} 条解码规则无效。`);
    const item = input as Record<string, unknown>;
    for (const field of ['database', 'table', 'column']) {
      if (typeof item[field] !== 'string' || !item[field] || (item[field] as string).length > 2048) {
        throw new Error(`第 ${index + 1} 条解码规则的 ${field} 配置无效。`);
      }
    }
    if (!decoders.has(item.decoder as string)) throw new Error(`第 ${index + 1} 条规则的解码方式无效。`);
    if (item.typeColumn !== undefined && (typeof item.typeColumn !== 'string' || !item.typeColumn || item.typeColumn.length > 2048)) {
      throw new Error(`第 ${index + 1} 条规则的 typeColumn 配置无效。`);
    }
    return {
      database: item.database as string, table: item.table as string, column: item.column as string,
      decoder: item.decoder as DecoderRule['decoder'],
      ...(typeof item.typeColumn === 'string' ? { typeColumn: item.typeColumn } : {})
    };
  });
}

/** 精确列规则放在最前面，使界面上的选择能覆盖后面的通配规则。 */
export function setColumnRule(rules: DecoderRule[], rule: DecoderRule): DecoderRule[] {
  const key = (entry: DecoderRule) => [entry.database.replaceAll('\\', '/'), entry.table, entry.column].join('\0').toLowerCase();
  return normalizeRules([rule, ...rules.filter(entry => key(entry) !== key(rule))]);
}
