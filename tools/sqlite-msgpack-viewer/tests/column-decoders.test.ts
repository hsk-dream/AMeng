import assert from 'node:assert/strict';
import { test } from 'node:test';
import { encode, ExtData } from '@msgpack/msgpack';
// Webview 模块直接由构建器加载；此处运行同一 JavaScript 实现。
// @ts-ignore -- 浏览器模块未生成 TypeScript 声明。
import { decodeColumnValue, resolveColumnDecoder, resolveColumnRule } from '../src/column-decoders.js';

const context = {
    database: 'E:\\AMeng\\data\\ameng_checkpoints.db',
    table: 'checkpoint_blobs', column: 'blob', row: { type: 'msgpack' },
};
const rule = { database: 'ameng_checkpoints.db', table: 'checkpoint_blobs', column: 'blob', decoder: 'auto' };

// 合成扩展严格采用本机 jsonplus.py 的元组布局，不读取任何实际数据库。
function extension(code: number, payload: unknown): ExtData {
    return new ExtData(code, encode(payload, { useBigInt64: true }));
}

test('rules isolate databases and support basename, path separators, globstar and case-insensitive identifiers', () => {
    assert.equal(resolveColumnDecoder([rule], context), 'langgraph');
    assert.equal(resolveColumnDecoder([rule], { ...context, database: 'E:/other/private.db' }), null);
    assert.equal(resolveColumnDecoder([{ ...rule, database: 'E:/AMeng/**/ameng_*.db' }], {
        ...context, table: 'CHECKPOINT_BLOBS', column: 'BLOB',
    }), 'langgraph');
    assert.equal(resolveColumnDecoder([{ ...rule, database: 'E:/AMeng/*.db' }], context), null);
    assert.equal(resolveColumnDecoder([{ ...rule, database: 'E:/AMeng/**/ameng_*.db' }], {
        ...context, database: 'E:/AMeng/ameng_checkpoints.db',
    }), 'langgraph');
});

test('first matching rule wins including explicit none and invalid decoders fail closed', () => {
    assert.equal(resolveColumnDecoder([{ ...rule, decoder: 'none' }, rule], context), null);
    assert.equal(resolveColumnDecoder([{ ...rule, decoder: 'json' }, rule], context), 'json');
    assert.throws(() => resolveColumnDecoder([{ ...rule, decoder: '__proto__' }], context), /unsupported.*decoder/i);
});

test('column rule lookup preserves configured auto without depending on a row', () => {
    // 列头必须展示配置本身，不能随当前页第一行的序列化格式变化。
    const columnContext = { database: context.database, table: context.table, column: context.column };
    assert.deepEqual(resolveColumnRule([rule], columnContext), rule);
    assert.deepEqual(resolveColumnRule([{ ...rule, decoder: 'none' }, rule], columnContext), { ...rule, decoder: 'none' });
    assert.equal(resolveColumnRule([rule], { ...columnContext, database: 'other.db' }), null);
    assert.throws(() => resolveColumnRule([{ ...rule, decoder: 'invalid' }], columnContext), /unsupported.*decoder/i);
});

test('auto selects only known type-column formats and permits a custom type column', () => {
    assert.equal(resolveColumnDecoder([rule], { ...context, row: { type: 'json' } }), 'json');
    for (const type of ['pickle', 'bytes', 'bytearray', 'null', undefined]) {
        assert.equal(resolveColumnDecoder([rule], { ...context, row: { type } }), null);
    }
    assert.equal(resolveColumnDecoder([{ ...rule, typeColumn: 'format' }], {
        ...context, row: { format: 'msgpack', type: 'pickle' },
    }), 'langgraph');
});

test('ordinary MessagePack and JSON preserve Chinese data and provide a bounded pretty preview', () => {
    const original = { message: '你好', nested: [true, null, { count: 3 }] };
    const result = decodeColumnValue(encode(original), 'msgpack');
    assert.deepEqual(result.value, original);
    assert.equal(result.json, JSON.stringify(original, null, 2));
    assert.match(result.summary, /你好/);
    assert.deepEqual(decodeColumnValue(new TextEncoder().encode(result.json), 'json').value, original);
    assert.ok(decodeColumnValue(encode('长'.repeat(1000)), 'msgpack').summary.length <= 160);
});

test('nested LangGraph HumanMessage and AIMessage flatten Pydantic fields while preserving message metadata', () => {
    const human = extension(5, ['langchain_core.messages.human', 'HumanMessage', {
        content: '你好，请介绍一下你自己', additional_kwargs: {}, response_metadata: {}, type: 'human', id: 'synthetic-human',
    }, 'model_validate_json']);
    const ai = extension(4, ['langchain_core.messages.ai', 'AIMessage', {
        content: '我是测试助手。', additional_kwargs: { tool_calls: [] }, response_metadata: { model_name: 'synthetic' }, type: 'ai',
    }]);
    const result = decodeColumnValue(encode({ channel_values: { messages: [human, ai] } }), 'langgraph');
    assert.deepEqual(result.value, { channel_values: { messages: [
        { content: '你好，请介绍一下你自己', additional_kwargs: {}, response_metadata: {}, type: 'human', id: 'synthetic-human' },
        { content: '我是测试助手。', additional_kwargs: { tool_calls: [] }, response_metadata: { model_name: 'synthetic' }, type: 'ai' },
    ] } });
});

test('all LangGraph extension layouts are decoded as data and never execute named constructors or methods', () => {
    for (const code of [0, 1, 2, 3, 6]) {
        const payload = code === 6 ? ['<i8', [2], 'C', new Uint8Array([1, 2])] :
            ['os', 'system', code === 2 ? { command: 'synthetic-only' } : ['synthetic-only'], 'call'];
        const result = decodeColumnValue(encode(extension(code, payload)), 'langgraph');
        assert.equal(result.value.$type, 'langgraph-extension');
        assert.equal(result.value.code, code);
        assert.equal(result.value.payload[0], payload[0]);
    }
    assert.deepEqual(decodeColumnValue(encode(extension(7, { value: '增量' })), 'langgraph').value, { value: '增量' });
});

test('unknown extensions and malformed model constructs remain visible without data loss', () => {
    const unknown = new ExtData(91, new Uint8Array([0, 255, 16]));
    assert.deepEqual(decodeColumnValue(encode(unknown), 'langgraph').value,
        { $type: 'msgpack-extension', code: 91, base64: 'AP8Q' });
    const malformed = extension(5, ['unknown', 'Thing', 'not model fields']);
    assert.deepEqual(decodeColumnValue(encode(malformed), 'langgraph').value,
        { $type: 'langgraph-extension', code: 5, payload: ['unknown', 'Thing', 'not model fields'] });
    assert.equal(decodeColumnValue(encode(extension(0, ['uuid', 'UUID', 'abc'])), 'msgpack').value.$type, 'msgpack-extension');
});

test('unrecognized Pydantic tuple layouts preserve extra serialized data', () => {
    const payload = ['custom', 'Model', { content: '保留字段' }, 'future-method', { extra: '不可丢失' }];
    assert.deepEqual(decodeColumnValue(encode(extension(5, payload)), 'langgraph').value,
        { $type: 'langgraph-extension', code: 5, payload });
});

test('invalid UTF-8 MessagePack strings are rejected instead of replaced', () => {
    assert.throws(() => decodeColumnValue(new Uint8Array([0xa1, 0xff]), 'msgpack'), /UTF|MessagePack/i);
});

test('non-string MessagePack map keys fail explicitly before numeric and string keys can collide', () => {
    // 合法 MessagePack map 的整数 1 与字符串 "1" 是两个不同的键，不能静默转为同一个对象属性。
    const collision = new Uint8Array([0x82, 0x01, 0xa7, ...new TextEncoder().encode('numeric'),
        0xa1, 0x31, 0xa6, ...new TextEncoder().encode('string')]);
    for (const decoder of ['msgpack', 'langgraph']) {
        assert.throws(() => decodeColumnValue(collision, decoder), /only.*string.*keys|只支持字符串键/i);
    }
    // 扩展体也通过同一严格 map 解码入口，不能绕过键类型约束。
    const nested = encode(new ExtData(7, collision));
    assert.throws(() => decodeColumnValue(nested, 'langgraph'), /only.*string.*keys|只支持字符串键/i);
    assert.deepEqual(decodeColumnValue(encode({ '1': 'string', nested: { message: '正常字段' } }), 'langgraph').value,
        { '1': 'string', nested: { message: '正常字段' } });
});

test('64-bit integers, binary and nonfinite floats have lossless JSON tags', () => {
    const bytes = encode({ unsigned: 18446744073709551615n, signed: -9223372036854775808n,
        binary: new Uint8Array([0, 128, 255]), infinity: Infinity, nan: NaN }, { useBigInt64: true });
    assert.deepEqual(decodeColumnValue(bytes, 'msgpack').value, {
        unsigned: { $type: 'bigint', value: '18446744073709551615' },
        signed: { $type: 'bigint', value: '-9223372036854775808' },
        binary: { $type: 'binary', base64: 'AID/' },
        infinity: { $type: 'float', value: 'Infinity' }, nan: { $type: 'float', value: 'NaN' },
    });
    // 内建时间戳扩展也保留原始位，避免 Date 丢失纳秒信息。
    assert.deepEqual(decodeColumnValue(encode(new ExtData(-1, new Uint8Array([0, 0, 0, 1]))), 'msgpack').value,
        { $type: 'msgpack-extension', code: -1, base64: 'AAAAAQ==' });
});

test('XSS strings and prototype-shaped JSON properties stay inert data', () => {
    const dangerous = '<img src=x onerror=alert(1)>';
    assert.equal(decodeColumnValue(encode(dangerous), 'msgpack').value, dangerous);
    const result = decodeColumnValue('{"__proto__":{"polluted":true},"constructor":"text"}', 'json');
    assert.equal(Object.hasOwn(result.value, '__proto__'), true);
    assert.equal(result.value.__proto__.polluted, true);
    assert.equal(({} as { polluted?: boolean }).polluted, undefined);
});

test('damaged data, unsupported decoders and oversize input produce useful errors', () => {
    for (const bytes of [new Uint8Array(), new Uint8Array([0x92, 0x01]), new Uint8Array([0xc1]), new Uint8Array([1, 2])]) {
        assert.throws(() => decodeColumnValue(bytes, 'msgpack'), /MessagePack|msgpack/i);
    }
    assert.throws(() => decodeColumnValue(encode(new ExtData(5, new Uint8Array([0x92]))), 'langgraph'), /MessagePack|extension/i);
    assert.throws(() => decodeColumnValue(new Uint8Array([0xff]), 'json'), /UTF|JSON/i);
    assert.throws(() => decodeColumnValue(encode(null), 'pickle'), /unsupported.*decoder/i);
    assert.throws(() => decodeColumnValue(new Uint8Array(16 * 1024 * 1024 + 1), 'msgpack'), /16 MiB/i);
});

test('deeply nested containers and recursive extension payloads are bounded', () => {
    let nested: unknown = 'leaf';
    for (let i = 0; i < 80; i++) nested = [nested];
    assert.throws(() => decodeColumnValue(encode(nested, { maxDepth: 100 }), 'msgpack'), /depth|nest/i);
    let bytes = encode('leaf');
    for (let i = 0; i < 80; i++) bytes = encode(new ExtData(7, bytes));
    assert.throws(() => decodeColumnValue(bytes, 'langgraph'), /depth|nest/i);
});
