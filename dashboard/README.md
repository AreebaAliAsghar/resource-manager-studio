# ResMgr Studio dashboard

The browser interface for ResMgr Studio: edit a device spec, watch the generated C update as you type, and run it on
QNX with one click. Built with React, TypeScript, Vite, Mantine and the Monaco editor.

## Use it

Build it once, then let `resmgr serve` host it:

```bash
cd dashboard
npm install
npm run build          # writes dashboard/dist
cd ..
resmgr serve           # http://localhost:8000
```

Monaco and every other asset are bundled, so the dashboard works without an internet connection.

## Develop it

Run the API and the Vite dev server side by side. Vite forwards `/api` to port 8000 and reloads on every save:

```bash
resmgr serve           # terminal 1
cd dashboard
npm run dev            # terminal 2: http://localhost:5173
```

| Command | What it does |
|---|---|
| `npm run typecheck` | TypeScript check |
| `npm test` | Unit tests for the form ↔ YAML helpers (Node's built-in test runner) |
| `npm run build` | Type check, then production build into `dist/` |

## How it is put together

| File | Role |
|---|---|
| `src/api.ts` | Typed client for the API in spec §8.2 |
| `src/hooks.ts` | Target polling (every 10 s), live validation and generation, and following a run over Server-Sent Events |
| `src/specDoc.ts` | Keeps the form and the YAML in sync: form edits are applied to the YAML document, so comments survive |
| `src/components/SpecPanel.tsx` | Device editor: form and YAML views, problems list with jump-to-line |
| `src/components/CodePreview.tsx` | Read-only tabs for every generated file |
| `src/components/RunPanel.tsx` | Run button, stage timeline, checks table, logs and the report |
| `src/monaco.ts` | Bundles Monaco locally and sets its theme |
