# ML-PLAN: `Freedback-` *(Companion Hub: `FreedbackML`)*

**Updated:** `2027-01-01` | **Status:** `client_branches_ready_trainer_in_muse` | **`production_ready`: `false`**

## 1. Honest ML Task
Replace the legacy third-party translation/feedback API call (`backend/app/services/translator_service.py`) with our **owned Freedback LLM** served over HTTP from companion repo **`FreedbackML`**, starting in **shadow mode** (`origin/feat/freedback-shadow-mode` @ `896f335`).

## 2. Companion Repo Placement
- **Code home:** `FreedbackML` (migrate from **Muse**).
- **This repo holds:** `freedback_model_client.py`, `shadow_translate.py`, HTTP serving contract, and LangSmith trace forwarding gated on runtime key.

## 3. Data & Labeling
- Consented feedback translation/classification pairs + labeled synthetic test pairs (synthetic strictly marked synthetic).

## 4. Pre-Committed Eval Bar (Set Before Training)
| Metric | Threshold to Replace Legacy API |
|---|---|
| Exact format / JSON contract compliance | `>= 98%` |
| Translation / classification quality vs. held-out set | `>= 0.80` macro-F1 / human parity |
| Shadow-mode error rate (`5xx` / timeout) | `< 1%` |
| Human scoring pass | Required before `production_ready: true` |

## 5. Serving & Cutover Policy
- `production_ready` remains **`false`** until held-out evals AND human review pass.
- No rule-based fallback or third-party LLM output may ever be presented as our model's output.

## 6. Cloud GPU Budget & Cost Tracking
- **Approved tier (`2027-01-01`):** **`$0` free tier only** — **Google Colab free GPU** (or Kaggle GPU / Lightning AI free tier).
- **Estimated cost:** `$0.00` (free-tier Colab).
- **Actual cost:** `$0.00` (trainer source not yet migrated from **Muse**).
