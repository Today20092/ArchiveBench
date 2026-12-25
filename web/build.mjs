import { build } from 'esbuild';

await Promise.all([
  build({
    entryPoints: ['report/app.js'],
    bundle: true,
    minify: true,
    format: 'iife',
    outfile: 'archivebench/assets/report.js',
    legalComments: 'inline',
  }),
  build({
    entryPoints: ['web/app.js'],
    bundle: true,
    minify: true,
    format: 'iife',
    outfile: 'archivebench/assets/app.js',
    legalComments: 'inline',
  }),
]);
