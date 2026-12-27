# Third-party notices

Native driver query bindings reference NVIDIA NVENC and AMD AMF interface declarations. Their MIT notices ship in [native-notices.txt](archivebench/native-notices.txt). No vendor SDK or driver binaries are bundled.

The terminal UI uses Textual (MIT), with Python dependencies resolved in `uv.lock`. Textual's license is provided in its installed distribution: https://github.com/Textualize/textual/blob/main/LICENSE. Dependency license files must accompany redistributed packages.

Archive hashing uses [blake3](https://github.com/oconnor663/blake3-py), licensed CC0-1.0 or Apache-2.0. It is installed from PyPI as a separate package and is not bundled. Its license files are in its installed distribution.

The offline report bundles `@tanstack/charts` 1.5.0 and its JavaScript dependencies. Their retained license comments are included in `archivebench/assets/report.js`. Dependency versions and integrity hashes are recorded in `pnpm-lock.yaml`; inspect each package's license when redistributing modified bundles.

TanStack Charts: Copyright TanStack contributors, MIT license. See https://github.com/TanStack/charts/blob/main/LICENSE.

The Web UI bundle (`archivebench/assets/app.js`) also includes `@tanstack/table-core` 9.3.1 and its dependency `@tanstack/store`.

It also bundles these libraries. Exact versions are in `package.json` and `pnpm-lock.yaml`:

- [React](https://github.com/react/react) and React DOM, MIT.
- [UI SDK](https://github.com/vercel-labs/ui) (`@ui-sdk/react`, `@ui-sdk/core`), Apache-2.0.
- [shadcn/ui](https://github.com/shadcn-ui/ui) components, copied into `web/components/ui/` and changed, and [cn](https://github.com/shadcn-ui/cn), MIT.
- [TanStack Query](https://github.com/TanStack/query), [TanStack Router](https://github.com/TanStack/router) and TanStack Table for React, MIT.
- [Lucide](https://github.com/lucide-icons/lucide) icons, ISC.
- [class-variance-authority](https://github.com/joe-bell/cva), Apache-2.0.

`archivebench/assets/app.css` is generated with [Tailwind CSS](https://github.com/tailwindlabs/tailwindcss) and [tw-animate-css](https://github.com/Wombosvideo/tw-animate-css), both MIT.

TanStack Table and TanStack Store: Copyright TanStack contributors, MIT license. See https://github.com/TanStack/table/blob/main/LICENSE and https://github.com/TanStack/store/blob/main/LICENSE.

The report uses system fonts and includes no downloaded font assets. FFmpeg, its codec implementations and VMAF are installed separately; their licenses and codec patent obligations are independent of this project's source license. This repository does not bundle FFmpeg or camera footage.

On Linux, when no FFmpeg with `libvmaf`, `libx264` and `libx265` is on PATH, `scripts/install.sh` downloads a GPL build of FFmpeg to the user's own computer, directly from its publisher, [BtbN/FFmpeg-Builds](https://github.com/BtbN/FFmpeg-Builds). The build's license file stays beside it in `~/.local/share/archivebench/ffmpeg`. ArchiveBench runs it as a separate program and does not redistribute it.

Optional native review invokes an independently installed [video-compare](https://github.com/pixop/video-compare), licensed GPL-2.0. No executable or source from it is bundled. Redistributing its binaries requires a separate licensing review and compliance with its license.
