# Backup Center - web UI

React 18 + TypeScript + Vite + Tailwind CSS + shadcn/ui (components live in `src/components/ui`), TanStack Query/Table,
React Hook Form + Zod, Recharts, react-router, Lucide icons.

The UI talks to the FastAPI backend only through `/api/v1` (same-origin session cookie + `X-CSRF-Token` header on
mutating requests; the CSRF token is kept in memory only). The app contains **no mock data**.

## Scripts

| Command | Purpose |
| --- | --- |
| `npm run dev` | Vite dev server on :5173, `/api` proxied to `http://localhost:8080` (override with `VITE_API_TARGET`) |
| `npm run build` | type-check + production build into `dist/` (used by the Dockerfile: `npm ci && npm run build`) |
| `npm run lint` | ESLint |
| `npm run typecheck` | `tsc --noEmit` |
| `npm test` | Vitest + React Testing Library unit/component tests |
| `npm run test:e2e` | Playwright specs in `e2e/` |

Node/npm are not required on the host; run everything through Docker, for example:

```bash
cd frontend
D="docker run --rm --user $(id -u):$(id -g) -e HOME=/tmp -e npm_config_cache=/tmp/npm -v $PWD:/app -w /app node:22.12-alpine"
$D npm ci
$D npm run lint && $D npm run typecheck && $D npm test && $D npm run build
```

## End-to-end tests

The specs in `e2e/` intercept `/api/v1/**` with `page.route` (see `e2e/helpers.ts`), so they need no backend. By default
Playwright serves the production build in `dist/` with `e2e/serve-dist.mjs` (dependency-free static server with SPA
fallback) on 127.0.0.1:4173, so run `npm run build` first with the Node image (native rollup binaries are libc
specific, so do not build inside the Playwright image).

```bash
# mocked specs (Playwright image must match @playwright/test 1.48.0)
$D npm run build
docker run --rm --ipc=host --user $(id -u):$(id -g) -e HOME=/tmp -v $PWD:/app -w /app \
  mcr.microsoft.com/playwright:v1.48.0-jammy npx playwright test
```

### E2E against the demo stack

`BASE_URL` points the same specs at a running deployment instead of the preview server (no web server is started):

```bash
docker run --rm --ipc=host --network host --user $(id -u):$(id -g) -e HOME=/tmp -e BASE_URL=http://localhost:8080 \
  -v $PWD:/app -w /app mcr.microsoft.com/playwright:v1.48.0-jammy npx playwright test
```

Note: the specs install their own `page.route` mocks, so even with `BASE_URL` set they still exercise the UI against the
mocked contract. To exercise the real backend, remove/skip the `mockApi(...)` calls in a copy of a spec or write specs
that log in with real demo credentials (supply them via environment variables; none are hard-coded here).

## Layout

```
src/api         client (CSRF, error mapping), react-query hooks, API types
src/components  shared components (status badges, progress, error panel, layout) and ui/ (shadcn primitives)
src/features    page-specific components (sources wizard, jobs, snapshots, ...)
src/lib         formatting, auth and theme providers
src/pages       routed pages (lazy-loaded)
e2e             Playwright specs and test-only API mock helpers
```

## Conventions

- Verification status colours: only `passed` is green. `not_tested`/`pending`/`not_applicable` are neutral grey,
  `warning` amber, `failed` red. A source whose latest backup is fresh but whose restore test has not passed is
  `unproven` (amber), never "protected".
- Progress bars are determinate only when `bytes_total` is known, otherwise indeterminate; ETA is shown only when the
  API returns `eta_seconds`.
- Secrets are write-only: the UI shows "stored" chips from `SourceOut.secrets` and sends secret fields only when the
  user typed a new value. Secret file paths are never sent.
- Infrastructure settings (`BACKUP_ROOT`, storage mode, port) are read-only in the UI: they require editing
  `.env`/Compose and restarting the containers.
