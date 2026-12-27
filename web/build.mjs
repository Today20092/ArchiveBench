import { execFile } from 'node:child_process';
import { readFile, writeFile } from 'node:fs/promises';
import { promisify } from 'node:util';
import { build } from 'esbuild';

const bundle = (entry, outfile, options) =>
  build({
    entryPoints: [entry],
    bundle: true,
    minify: true,
    format: 'iife',
    outfile,
    legalComments: 'inline',
    ...options,
  });

async function styles(outfile) {
  const cli = 'node_modules/@tailwindcss/cli/dist/index.mjs';
  await promisify(execFile)(process.execPath, [cli, '-i', 'web/app.css', '-o', outfile, '--minify']);
  // One line ending on every system, so that the committed file can be compared.
  await writeFile(outfile, (await readFile(outfile, 'utf8')).replaceAll('\r\n', '\n'));
}

await Promise.all([
  bundle('report/app.js', 'archivebench/assets/report.js', { tsconfigRaw: '{}' }),
  bundle('web/app.js', 'archivebench/assets/app.js', {
    jsx: 'automatic',
    define: { 'process.env.NODE_ENV': '"production"' },
  }),
  styles('archivebench/assets/app.css'),
]);
