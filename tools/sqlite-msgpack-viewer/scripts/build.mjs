import { build } from 'esbuild';
import { mkdir } from 'node:fs/promises';

// 分别打包主机、SQLite 工作线程和页面代码；工作线程避免查询阻塞 VS Code。
await mkdir('dist', { recursive: true });
await Promise.all([
  build({ entryPoints: ['src/extension.ts'], outfile: 'dist/extension.cjs', bundle: true, platform: 'node', format: 'cjs', target: 'node22', external: ['vscode', 'node:sqlite'] }),
  build({ entryPoints: ['src/worker.ts'], outfile: 'dist/worker.cjs', bundle: true, platform: 'node', format: 'cjs', target: 'node22', external: ['node:sqlite'] }),
  build({ entryPoints: ['src/webview.js'], outfile: 'dist/webview.js', bundle: true, platform: 'browser', format: 'iife', target: 'es2022' })
]);
