import { decode, ExtData, ExtensionCodec } from '@msgpack/msgpack';

const MAX_SOURCE_BYTES = 16 * 1024 * 1024;
const MAX_DEPTH = 64;
const MAX_NODES = 100000;
const DECODERS = new Set(['none', 'msgpack', 'langgraph', 'json', 'auto']);

/** 统一 Windows/URI 路径分隔符；不含目录的规则仅匹配文件名。 */
function matchesDatabase(pattern, database) {
    const normalizedPattern = pattern.replace(/\\/g, '/');
    const normalizedPath = database.replace(/\\/g, '/');
    const candidate = normalizedPattern.includes('/') ? normalizedPath : normalizedPath.split('/').pop();
    let expression = '';
    for (let i = 0; i < normalizedPattern.length; i++) {
        const character = normalizedPattern[i];
        if (character === '*' && normalizedPattern[i + 1] === '*') {
            i++;
            // **/ 允许零层或多层目录，普通 * 始终不跨目录。
            if (normalizedPattern[i + 1] === '/') {
                expression += '(?:.*/)?';
                i++;
            } else expression += '.*';
        } else if (character === '*') expression += '[^/]*';
        else expression += character.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    }
    return new RegExp(`^${expression}$`, 'i').test(candidate);
}

/** 按顺序选择首个匹配规则；保留 auto/none 配置，列头不依赖任意一行的数据。 */
export function resolveColumnRule(rules, context) {
    for (const rule of rules || []) {
        if (!rule || typeof rule.database !== 'string' || typeof rule.table !== 'string' || typeof rule.column !== 'string') continue;
        if (!matchesDatabase(rule.database, context.database) ||
            rule.table.toLowerCase() !== context.table.toLowerCase() ||
            rule.column.toLowerCase() !== context.column.toLowerCase()) continue;
        if (!DECODERS.has(rule.decoder)) throw new Error(`Unsupported column decoder: ${String(rule.decoder)}`);
        return rule;
    }
    return null;
}

/** 单元格复用相同的首条规则匹配；auto 仅识别同行中安全的已知序列化格式。 */
export function resolveColumnDecoder(rules, context) {
    const rule = resolveColumnRule(rules, context);
    if (!rule || rule.decoder === 'none') return null;
    if (rule.decoder !== 'auto') return rule.decoder;
    const format = context.row?.[rule.typeColumn || 'type'];
    if (format === 'msgpack') return 'langgraph';
    if (format === 'json') return 'json';
    return null;
}

/** 浏览器和 Node 共用的无损二进制展示，不依赖 Buffer 或 DOM。 */
function base64(bytes) {
    const chunks = [];
    for (let offset = 0; offset < bytes.length; offset += 32768) {
        chunks.push(String.fromCharCode(...bytes.subarray(offset, offset + 32768)));
    }
    return btoa(chunks.join(''));
}

const extensionCodec = new ExtensionCodec();
// 默认时间戳解码会降为毫秒 Date；保留扩展原文可避免纳秒精度损失。
extensionCodec.register({ type: -1, decode: (bytes, code) => new ExtData(code, bytes) });

/**
 * 在第三方解码器分配容器之前检查嵌套和节点预算，并严格校验字符串 UTF-8。
 * 扩展体在作为独立 MessagePack 解包时再次检查，未知扩展仍按不透明字节保留。
 */
function checkMessagePack(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
    const utf8 = new TextDecoder('utf-8', { fatal: true });
    const pending = [1];
    let offset = 0;
    let nodes = 0;
    function consume(length) {
        const start = offset;
        if (length > bytes.length - offset) throw new Error('Truncated MessagePack value');
        offset += length;
        return start;
    }
    function length(width) {
        const start = consume(width);
        return width === 1 ? view.getUint8(start) : width === 2 ? view.getUint16(start) : view.getUint32(start);
    }
    while (pending.length) {
        if (pending[pending.length - 1] === 0) {
            pending.pop();
            continue;
        }
        if (pending.length - 1 > MAX_DEPTH) throw new Error(`Maximum nesting depth ${MAX_DEPTH} exceeded`);
        if (++nodes > MAX_NODES) throw new Error(`Maximum decoded node count ${MAX_NODES} exceeded`);
        pending[pending.length - 1]--;
        const token = bytes[consume(1)];
        let children = 0;
        let stringLength;
        if (token <= 0x7f || token >= 0xe0 || token === 0xc0 || token === 0xc2 || token === 0xc3) continue;
        if (token >= 0x80 && token <= 0x8f) children = (token & 15) * 2;
        else if (token >= 0x90 && token <= 0x9f) children = token & 15;
        else if (token >= 0xa0 && token <= 0xbf) stringLength = token & 31;
        else if (token >= 0xc4 && token <= 0xc6) consume(length(2 ** (token - 0xc4)));
        else if (token >= 0xc7 && token <= 0xc9) consume(length(2 ** (token - 0xc7)) + 1);
        else if (token === 0xca) consume(4);
        else if (token === 0xcb) consume(8);
        else if (token >= 0xcc && token <= 0xcf) consume(2 ** (token - 0xcc));
        else if (token >= 0xd0 && token <= 0xd3) consume(2 ** (token - 0xd0));
        else if (token >= 0xd4 && token <= 0xd8) consume(2 ** (token - 0xd4) + 1);
        else if (token >= 0xd9 && token <= 0xdb) stringLength = length(2 ** (token - 0xd9));
        else if (token === 0xdc || token === 0xdd) children = length(token === 0xdc ? 2 : 4);
        else if (token === 0xde || token === 0xdf) children = length(token === 0xde ? 2 : 4) * 2;
        else throw new Error(`Invalid MessagePack token 0x${token.toString(16)}`);
        if (stringLength !== undefined) {
            const start = consume(stringLength);
            utf8.decode(bytes.subarray(start, offset));
        }
        if (children) {
            if (children > MAX_NODES - nodes) throw new Error(`Maximum decoded node count ${MAX_NODES} exceeded`);
            pending.push(children);
        }
    }
    if (offset !== bytes.length) throw new Error('Trailing bytes after MessagePack value');
}

function unpack(bytes) {
    checkMessagePack(bytes);
    return decode(bytes, {
        extensionCodec, useBigInt64: true,
        // 库默认会把数字键 1 和字符串键 "1" 合并成同名对象属性；明确拒绝，令 UI 回退原始字节。
        mapKeyConverter: key => {
            if (typeof key !== 'string') throw new Error('MessagePack maps only support string keys（只支持字符串键）');
            return key;
        },
        maxStrLength: MAX_SOURCE_BYTES, maxBinLength: MAX_SOURCE_BYTES, maxExtLength: MAX_SOURCE_BYTES,
        maxArrayLength: MAX_NODES, maxMapLength: MAX_NODES,
    });
}

/**
 * 只生成 JSON 展示数据。LangGraph 的模块名、构造器、方法名始终当作数据，
 * 不导入 Python 类、不调用方法；递归扩展共享深度与节点预算。
 */
function toJsonSafe(value, decoder, budget, depth = 0) {
    if (depth > MAX_DEPTH) throw new Error(`Maximum nesting depth ${MAX_DEPTH} exceeded`);
    if (++budget.nodes > MAX_NODES) throw new Error(`Maximum decoded node count ${MAX_NODES} exceeded`);
    if (typeof value === 'bigint') return { $type: 'bigint', value: value.toString() };
    if (typeof value === 'number' && !Number.isFinite(value)) return { $type: 'float', value: String(value) };
    if (value instanceof Uint8Array) return { $type: 'binary', base64: base64(value) };
    if (value instanceof ExtData) {
        if (decoder !== 'langgraph' || value.type < 0 || value.type > 7) {
            return { $type: 'msgpack-extension', code: value.type, base64: base64(value.data) };
        }
        const payload = toJsonSafe(unpack(value.data), decoder, budget, depth + 1);
        // DeltaSnapshot 仅包装数据；Pydantic 扩展的第三项是完整模型字段。
        if (value.type === 7) return payload;
        if ((value.type === 4 || value.type === 5) && Array.isArray(payload) &&
            (payload.length === 3 || (value.type === 5 && payload.length === 4 && payload[3] === 'model_validate_json')) &&
            typeof payload[0] === 'string' && typeof payload[1] === 'string' &&
            payload[2] && typeof payload[2] === 'object' && !Array.isArray(payload[2])) {
            return payload[2];
        }
        return { $type: 'langgraph-extension', code: value.type, payload };
    }
    if (Array.isArray(value)) return value.map(item => toJsonSafe(item, decoder, budget, depth + 1));
    if (value && typeof value === 'object') {
        const result = {};
        for (const [key, item] of Object.entries(value)) {
            // defineProperty 保留 __proto__ 等合法字段，避免触发原型 setter。
            Object.defineProperty(result, key, {
                value: toJsonSafe(item, decoder, budget, depth + 1), enumerable: true, writable: true, configurable: true,
            });
        }
        return result;
    }
    return value;
}

/** 解码单个完整值；超过源字节、递归或节点限制时明确报错，交由 UI 保留原文。 */
export function decodeColumnValue(bytes, decoder) {
    if (!['msgpack', 'langgraph', 'json'].includes(decoder)) throw new Error(`Unsupported column decoder: ${String(decoder)}`);
    if (typeof bytes === 'string' && decoder === 'json') {
        if (bytes.length > MAX_SOURCE_BYTES) throw new Error('Column source exceeds 16 MiB limit');
        bytes = new TextEncoder().encode(bytes);
    }
    if (!(bytes instanceof Uint8Array)) throw new Error('Column decoder requires Uint8Array source bytes');
    if (bytes.byteLength > MAX_SOURCE_BYTES) throw new Error('Column source exceeds 16 MiB limit');
    try {
        const decoded = decoder === 'json' ? JSON.parse(new TextDecoder('utf-8', { fatal: true }).decode(bytes)) : unpack(bytes);
        const value = toJsonSafe(decoded, decoder, { nodes: 0 });
        const json = JSON.stringify(value, null, 2);
        const compact = JSON.stringify(value);
        const summary = compact.length <= 160 ? compact : `${compact.slice(0, 159)}…`;
        return { value, json, summary };
    } catch (error) {
        const format = decoder === 'json' ? 'JSON' : 'MessagePack';
        throw new Error(`${format} column decode failed: ${error instanceof Error ? error.message : String(error)}`);
    }
}
