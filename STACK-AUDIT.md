# STACK-AUDIT: `Freedback-`

**Audited:** `2027-01-01` | **Default Branch:** `main`

## Nine Workstream Audit

| Workstream | Current State (Verified from Repo) | Gaps / Action |
|---|---|---|
| **Frontend** | Next.js / React app under `frontend/` | Wire owned-model shadow-mode indicator once `FreedbackML` serves HTTP |
| **Backend / API** | FastAPI backend under `backend/` (Stripe webhook fail-closed, CORS narrowed, security headers, `flake8` 0 issues) | Existing `translator_service.py` uses OpenAI v1 SDK — migrate off third-party LLM API once `FreedbackML` clears eval bar |
| **Database** | `database/` schema + `docker-compose.yml` (hardcoded dev password removed `39513ae`) | Wire standalone PostgreSQL (Aiven free tier `free-1-1gb`) |
| **Auth** | JWT auth hardened (`fix/harden-jwt-auth-config` merged) | End-to-end RBAC & session smoke test against live Postgres |
| **Cloud / Hosting** | Starter `infra/`, `monitoring/prometheus.yml`, `loadtest/k6_smoke.js` | Deploy FastAPI backend on Railway + live Prometheus/Sentry |
| **AI / ML** | Remote branches **`origin/feat/freedback-model-client` (`71b77b9`)** and **`origin/feat/freedback-shadow-mode` (`896f335`)** exist (client & shadow-mode wiring). **Trainer/tokenizer/transformer code is NOT on GitHub** (lives in **Muse**). | Reconcile shadow-mode client on `main`; migrate trainer to `FreedbackML` |
| **Hardware / Firmware** | Not applicable | Software-only product |
| **CI / CD & Tests** | `.github/workflows/ci.yml`, `tests/` (`unittest` **2/2 OK**, `flake8` **0**) | Fix pre-existing missing `frontend/package-lock.json` |
| **Repo Hygiene** | Hardened `.gitignore`, zero tracked `.env*` | Remove stale third-party OpenAI dependency after `FreedbackML` cutover |

## Baseline Status (`2027-01-01`)
- Backend lint & targeted tests: `py_compile` `0`, `flake8` `0`, `unittest` **2/2 OK**.
- Owned-model client & shadow mode: **already started** on `origin/feat/freedback-model-client` and `origin/feat/freedback-shadow-mode` (not yet merged to `main`).
