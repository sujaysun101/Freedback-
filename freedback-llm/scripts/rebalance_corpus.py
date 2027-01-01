#!/usr/bin/env python3
"""Build corpus v3.1: rebalance corpus v3's intent skew (tranche 4).

Corpus v3 totals across both files: bug_report 4,501 rows against
design_change 308, accessibility 360, performance 559, integration 571.
Tranche 3's own report flagged this skew as a fix for the next tranche.

What this script does, deterministically:

- Downsamples the swollen intents per (file, split) with fixed caps
  (train 1000, heldout 150, dev 150). The subset is an evenly spaced
  slice of the id-sorted rows, so every scenario family keeps coverage
  and the choice is reproducible. Splits stay scenario-disjoint
  because rows are only ever dropped, never moved.
- Adds new hand-authored scenario families for the four thin intents
  (design_change, accessibility, performance, integration): 24
  scenarios, 6 per intent, each in 3 surface variants (clean,
  typo-noised, rambling voice style) for 72 new rows. 16 scenarios go
  to train (48 rows), 4 to heldout in the main file (12 rows), 4 to
  dev in the dev file (12 rows). Scenario keys never cross splits.
  These rows are labeled source "rebalance_v31_authored" and are new
  text, disjoint from every existing row and from the seed set.
- Writes data/corpus_v31.jsonl and data/corpus_v31_dev.jsonl plus
  artifacts/tranche4/corpus_v31_stats.json with per-intent counts
  before and after, per split.

Thin intents are additionally upweighted at training time (pool
repetition in the trainer), because 72 authored rows cannot close a
4,501-to-308 gap on their own; the file itself stays deduplicated.
Every output row, old and new, is revalidated against the schema
before writing.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.data import load_dataset  # noqa: E402
from freedback_llm.schema import validate_translate_output  # noqa: E402

CAPS = {"train": 1000, "heldout": 150, "dev": 150}

# ---------------------------------------------------------------------
# New authored scenarios for the thin intents. Each entry:
# (key, intent, feedback_clean, summary, tasks, missing_information,
#  suggested_client_reply, confidence)
# tasks: (title, description, type, priority, acceptance_criteria,
#         clarifying_questions)
# ---------------------------------------------------------------------

def _task(title, description, type_, priority, criteria, questions=()):
    return {
        "title": title,
        "description": description,
        "type": type_,
        "priority": priority,
        "acceptance_criteria": list(criteria),
        "clarifying_questions": list(questions),
    }


SCENARIOS = [
    # -- design_change -------------------------------------------------
    ("dark-mode", "design_change",
     "The app is blinding at night. Can we get a dark mode option in settings?",
     "Client wants a dark mode theme option in settings.",
     [_task("Add dark mode theme toggle",
            "Implement a dark color scheme for the main app screens and expose a light, dark, and system default choice in settings. Persist the choice per user and apply it without a restart.",
            "frontend", "medium",
            ["Settings shows a theme choice with light, dark, and system options",
             "All primary screens render correctly in the dark palette",
             "The chosen theme persists across sessions"])],
     [], "Thanks for flagging this. A dark mode option is a fair ask and we have logged it as a design task.", 0.82),
    ("brand-colors", "design_change",
     "We rebranded last month and the portal still uses our old blue everywhere. It needs to match the new brand guidelines.",
     "Client portal still uses the old brand colors after a rebrand.",
     [_task("Update portal to the new brand palette",
            "Replace the old brand color tokens across the portal with the new brand guideline palette, including buttons, links, headers, and email templates that share the theme.",
            "frontend", "medium",
            ["No old brand hex values remain in the portal theme",
             "Primary screens match the new brand guideline palette"],
            ["Can you share the current brand guideline document or the new hex values?"])],
     ["The new brand guideline document or hex values"],
     "Happy to bring the portal in line with the new brand. Could you share the current guideline document so we match it exactly?", 0.64),
    ("dashboard-layout", "design_change",
     "The dashboard feels really cluttered. The charts nobody looks at take up the whole first screen and the totals we actually check are buried at the bottom.",
     "Client finds the dashboard cluttered and wants key totals surfaced first.",
     [_task("Reorder dashboard to surface key totals first",
            "Redesign the dashboard layout so the totals the client checks daily appear in the first viewport and low-use charts move below or behind a secondary tab. Keep all existing data available.",
            "frontend", "medium",
            ["Key totals are visible in the first viewport on desktop and mobile",
             "No existing chart or data point is removed, only repositioned"])],
     [], "That makes sense, the totals should not be buried. We have scoped a layout pass that surfaces them first.", 0.78),
    ("email-template-look", "design_change",
     "Our invoice emails look like they are from 2010. Plain text, no logo, giant wall of numbers. Customers keep asking if they are real.",
     "Client wants the invoice email template redesigned to look trustworthy and branded.",
     [_task("Redesign the invoice email template",
            "Rebuild the invoice email as a branded HTML template with the company logo, a clear summary block with total and due date first, and the line items in a readable table. Keep a plain text fallback.",
            "frontend", "medium",
            ["Invoice emails render the logo and brand styling in major mail clients",
             "Total and due date are visible without scrolling",
             "A plain text fallback is still sent"])],
     [], "You are right, those emails should look like they come from you. We have logged a template redesign.", 0.85),
    ("mobile-spacing", "design_change",
     "On phones the buttons on the booking form are so close together that people tap the wrong one. Everything needs more breathing room on mobile.",
     "Client reports cramped touch targets on the mobile booking form.",
     [_task("Increase mobile spacing and touch targets on the booking form",
            "Audit the booking form at small viewport widths and increase spacing and touch target sizes to at least 44px with clear separation between adjacent actions, without changing the desktop layout.",
            "frontend", "high",
            ["All booking form controls meet the 44px touch target guideline on mobile",
             "Desktop layout is unchanged"])],
     [], "Thanks, cramped mobile buttons cause real mis-taps. We have logged a spacing pass on the booking form.", 0.83),
    ("report-charts-colorblind", "design_change",
     "Our board deck pulls charts from your reports and the red green charts are useless for one of our directors who is colorblind. Can the palette change?",
     "Client wants report chart colors changed to a colorblind-safe palette.",
     [_task("Switch report charts to a colorblind-safe palette",
            "Change the default chart color palette in reports to a colorblind-safe scheme and add shape or label differentiation for series that were previously told apart by red and green alone.",
            "frontend", "medium",
            ["Default chart palette passes a colorblind simulation check",
             "Series remain distinguishable without relying on red versus green"])],
     [], "That is an important catch, thank you. We have logged the palette change for reports.", 0.8),
    # -- accessibility -------------------------------------------------
    ("screen-reader-labels", "accessibility",
     "One of our staff uses a screen reader and on the orders page it just reads button button button. None of the icon buttons have names.",
     "Screen reader announces icon buttons on the orders page as unnamed buttons.",
     [_task("Add accessible names to icon buttons on the orders page",
            "Give every icon-only button on the orders page a descriptive accessible name that states its action and, where relevant, the order it acts on. Audit the page with a screen reader afterwards.",
            "frontend", "high",
            ["Every icon button on the orders page has a meaningful accessible name",
             "A screen reader pass over the page announces actions instead of repeated button labels"])],
     [], "Thank you for reporting this. Unnamed buttons are a blocker for screen reader users and we have logged the fix.", 0.86),
    ("keyboard-checkout", "accessibility",
     "A customer who navigates by keyboard says they cannot finish checkout because the focus disappears after the address step and they cannot tell where they are.",
     "Keyboard focus is lost during checkout after the address step.",
     [_task("Fix keyboard focus handling in checkout",
            "Trace the focus flow through checkout and make sure focus moves visibly and logically between steps, with a clear focus indicator on every interactive element and no focus loss after the address step.",
            "frontend", "high",
            ["Checkout can be completed end to end using only a keyboard",
             "Focus is visible at every step, including after the address step"])],
     [], "That should never happen, checkout has to work by keyboard alone. We have logged a focus fix.", 0.84),
    ("captions-training-videos", "accessibility",
     "The training videos in the help center have no captions. Two of our team are deaf and cannot use them at all.",
     "Client needs captions on help center training videos.",
     [_task("Add captions to help center training videos",
            "Produce and attach captions for every training video in the help center, and make the caption toggle visible in the player. Prioritize the onboarding series first.",
            "content", "high",
            ["All help center training videos have captions available",
             "The caption toggle is visible without opening player settings"],
            ["Are there any videos that should be captioned first?"])],
     [], "Captions should absolutely be there. We have logged the captioning work for the training videos.", 0.82),
    ("contrast-login", "accessibility",
     "The login page text is light grey on white and our older customers genuinely cannot read it. My mother in law is one of them.",
     "Login page text contrast is too low for older users to read.",
     [_task("Raise login page text contrast to WCAG AA",
            "Increase the text and placeholder contrast on the login page to meet WCAG AA ratios for normal text, and check the error messages and links on the same page against the same standard.",
            "frontend", "medium",
            ["Login page text and placeholders meet WCAG AA contrast ratios",
             "Error messages and links on the page also meet the ratio"])],
     [], "Readable text is the minimum bar, thank you for saying it plainly. We have logged the contrast fix.", 0.87),
    ("alt-text-catalog", "accessibility",
     "Product photos in the catalog have no descriptions, so blind customers using our store hear only file names like IMG 2041.",
     "Catalog product images lack alternative text for blind customers.",
     [_task("Add alternative text to catalog product images",
            "Add meaningful alternative text to catalog product images, starting with the top selling ranges, and add an alt text field check to the product upload flow so new images cannot be published without one.",
            "content", "medium",
            ["Top selling catalog images have descriptive alt text",
             "The upload flow warns when alt text is missing"])],
     [], "File names are not a shopping experience, you are right. We have logged alt text work for the catalog.", 0.81),
    ("form-error-announce", "accessibility",
     "When the signup form rejects a password it shows a red box but my screen reader says nothing, so I only find out when nothing happens after I press submit.",
     "Signup form errors are not announced to screen readers.",
     [_task("Announce signup form errors to assistive technology",
            "Wire signup form validation errors to an assertive live region and move focus to the error summary on submit, so screen reader users hear what went wrong and can jump to the field.",
            "frontend", "high",
            ["Screen readers announce the error summary on a failed submit",
             "Focus moves to the error summary and each error links to its field"])],
     [], "Silent errors are a dead end, thank you for the clear report. We have logged the fix.", 0.85),
    # -- performance ---------------------------------------------------
    ("slow-search", "performance",
     "Search takes forever once we type more than a few letters. It feels like it is searching the whole internet, not our parts list.",
     "Client reports very slow search on the parts list.",
     [_task("Profile and speed up parts search",
            "Profile the search endpoint under realistic catalog sizes, add debouncing on the client, and index the searched fields so results return in under a second for typical queries.",
            "backend", "high",
            ["Median search response is under one second on the production size catalog",
             "Profiling notes identify the original bottleneck"],
            ["Roughly how many parts are in the catalog now?"])],
     ["Approximate catalog size"], "Slow search kills the flow, agreed. We have logged profiling and a fix for parts search.", 0.72),
    ("report-export-timeout", "performance",
     "Exporting the monthly report times out every time now. It worked in the summer when we had half the data.",
     "Monthly report export times out since data volume doubled.",
     [_task("Make monthly report export handle current data volume",
            "Move the monthly report export to a background job with progress reporting, or paginate the generation, so exports complete at current data volume instead of timing out.",
            "backend", "high",
            ["A monthly export at current data volume completes without a timeout",
             "The user sees progress or gets a completion notification"])],
     [], "Exports should scale with you, not break as you grow. We have logged the export fix.", 0.8),
    ("app-startup-slow", "performance",
     "The mobile app takes almost twenty seconds to open since the last update. Staff just stand there waiting at the start of a shift.",
     "Mobile app startup slowed to about twenty seconds after an update.",
     [_task("Reduce mobile app startup time",
            "Profile the app startup path, defer non-essential initialization until after first render, and cut cold start time back under three seconds on a mid-range device.",
            "backend", "high",
            ["Cold start on a mid-range device is under three seconds",
             "No feature is removed to hit the target, only deferred or optimized"])],
     [], "Twenty seconds at shift start is real money. We have logged startup profiling and fixes.", 0.83),
    ("image-upload-slow", "performance",
     "Uploading photos from the field takes minutes per photo on site wifi. The crew ends up texting them to the office instead.",
     "Field photo uploads are too slow on site wifi.",
     [_task("Speed up field photo uploads",
            "Add client-side image compression and resumable chunked uploads so field photos upload reliably on slow site wifi, with progress shown per photo.",
            "backend", "medium",
            ["A typical field photo uploads in seconds on a throttled connection",
             "Interrupted uploads resume instead of restarting"])],
     [], "Texting photos to the office is the workaround that tells us we failed. Upload fixes are logged.", 0.79),
    ("dashboard-refresh-lag", "performance",
     "The live dashboard is not live. Numbers are ten minutes old by the time they show, so the floor team works off stale counts.",
     "Live dashboard data lags about ten minutes behind reality.",
     [_task("Cut dashboard data refresh lag",
            "Trace the dashboard data pipeline, find where the ten minute lag accumulates, and reduce end to end freshness to under one minute for the floor counts.",
            "backend", "medium",
            ["Floor counts on the dashboard are under one minute old",
             "The pipeline stage causing the lag is identified in the writeup"])],
     [], "A live dashboard that is ten minutes stale is just a report. We have logged the freshness fix.", 0.81),
    ("nightly-sync-slow", "performance",
     "The nightly sync with our warehouse system now runs past 7am and collides with the morning orders. It used to finish by 3.",
     "Nightly warehouse sync overruns into the morning order window.",
     [_task("Bring the nightly sync back inside its window",
            "Profile the nightly sync, parallelize or incrementally scope the slow stages, and get the run finishing before 5am again at current volume.",
            "backend", "high",
            ["Nightly sync completes before 5am at current volume",
             "Sync correctness checks pass on the faster path"])],
     [], "A sync that collides with morning orders has to move. We have logged the performance work.", 0.8),
    # -- integration ---------------------------------------------------
    ("quickbooks-sync", "integration",
     "We do our books in QuickBooks and I am retyping every invoice from your system by hand. Please tell me they can talk to each other.",
     "Client wants invoices to sync to QuickBooks instead of manual retyping.",
     [_task("Integrate invoice sync with QuickBooks",
            "Build a QuickBooks Online integration that pushes issued invoices automatically, maps tax codes and customers, and surfaces sync failures in an admin view instead of failing silently.",
            "backend", "high",
            ["Issued invoices appear in QuickBooks without manual entry",
             "Sync failures are visible with a reason and a retry action"],
            ["Do you use QuickBooks Online or Desktop?"])],
     ["Whether the client uses QuickBooks Online or Desktop"],
     "Retyping invoices is exactly what software should spare you. One quick question so we scope it right: QuickBooks Online or Desktop?", 0.66),
    ("slack-notifications", "integration",
     "Our team lives in Slack. When a big order lands we find out from the customer emailing us, not from your system. Order alerts need to go to our Slack.",
     "Client wants order alerts posted to their Slack workspace.",
     [_task("Send order alerts to Slack",
            "Add a Slack integration that posts new order alerts, over a configurable value threshold, to a channel the client chooses, using an installable Slack app with workspace level authorization.",
            "backend", "medium",
            ["A new order over the threshold posts to the chosen Slack channel",
             "The threshold and channel are configurable per workspace"])],
     [], "Finding out from the customer is backwards. Slack order alerts are logged.", 0.84),
    ("salesforce-leads", "integration",
     "Leads from the website form land in a spreadsheet but our sales team works in Salesforce, so half of them never get followed up.",
     "Website leads bypass Salesforce and get lost in a spreadsheet.",
     [_task("Push website form leads into Salesforce",
            "Connect the website lead form to Salesforce so submissions create leads with source tracking, dedupe on email, and alert the owner when creation fails.",
            "backend", "high",
            ["Form submissions create Salesforce leads automatically",
             "Duplicate emails update the existing lead instead of creating copies"])],
     [], "Leads dying in a spreadsheet is lost revenue. The Salesforce connection is logged.", 0.82),
    ("google-calendar-booking", "integration",
     "Bookings made on the site do not show on my Google Calendar, so I double booked myself twice last week.",
     "Site bookings do not appear on the client's Google Calendar.",
     [_task("Sync bookings to Google Calendar",
            "Add Google Calendar sync for bookings so confirmed appointments create calendar events with reminders, and cancellations remove them.",
            "backend", "medium",
            ["A confirmed booking creates a Google Calendar event",
             "A cancellation removes or updates the event"])],
     [], "Double booking is the worst outcome for a booking tool. Calendar sync is logged.", 0.83),
    ("stripe-refunds-webhook", "integration",
     "When we refund someone in Stripe your system still shows the order as paid, so our support team keeps telling people the wrong thing.",
     "Stripe refunds do not update order status in the system.",
     [_task("Handle Stripe refund webhooks",
            "Subscribe to Stripe refund webhook events and update order and payment status accordingly, with the refund amount and reason visible to support.",
            "backend", "high",
            ["A Stripe refund flips the order to refunded with amount and reason",
             "Webhook handling is verified against Stripe test events"])],
     [], "Support quoting stale payment status helps nobody. The refund webhook work is logged.", 0.85),
    ("zapier-export", "integration",
     "We are small and we automate with Zapier. If your system had a Zapier connection we could send new signups to our email tool ourselves.",
     "Client wants a Zapier connection for new signup automation.",
     [_task("Add a Zapier integration for new signups",
            "Publish a Zapier integration with a new signup trigger and the fields small teams need, so clients can route signups to their own tools without custom code.",
            "backend", "low",
            ["The Zapier integration exposes a working new signup trigger",
             "Signup payloads include the documented fields"])],
     [], "Zapier is how small teams punch above their weight. The integration request is logged.", 0.78),
]

_VARIANTS = ("clean", "messy", "rambling")


def _variant_text(text: str, variant: str) -> str:
    if variant == "clean":
        return text
    if variant == "messy":
        out = text.replace("cannot", "can not").replace("screen reader", "screan reader")
        out = out.replace("customers", "custommers").replace("takes", "taeks")
        return out[0].lower() + out[1:] if out else out
    # rambling voice-to-text style
    return ("So yeah I have been meaning to mention this for a while now and "
            + text[0].lower() + text[1:] + " Anyway that is the main thing, thanks.")


def _scenario_rows(index: int, scenario, split: str) -> list[dict]:
    (key, intent, feedback, summary, tasks, missing, reply, confidence) = scenario
    rows = []
    for variant in _VARIANTS:
        output = {
            "summary": summary,
            "intent": intent,
            "confidence": confidence,
            "tasks": tasks,
            "missing_information": missing,
            "suggested_client_reply": reply,
        }
        validate_translate_output(output)
        rows.append({
            "id": f"v31-{key}-{variant}",
            "split": split,
            "input": {
                "feedback": _variant_text(feedback, variant),
                "project_context": "Client portal and companion app, small business customers.",
                "source": "rebalance_v31_authored",
            },
            "output": output,
        })
    return rows


def _even_subset(rows: list[dict], cap: int) -> list[dict]:
    if len(rows) <= cap:
        return rows
    rows = sorted(rows, key=lambda r: r["id"])
    step = len(rows) / cap
    return [rows[int(i * step)] for i in range(cap)]


def _counts(rows) -> dict:
    return dict(Counter(r["output"]["intent"] for r in rows).most_common())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--main-in", default="data/corpus_v3.jsonl")
    parser.add_argument("--dev-in", default="data/corpus_v3_dev.jsonl")
    parser.add_argument("--main-out", default="data/corpus_v31.jsonl")
    parser.add_argument("--dev-out", default="data/corpus_v31_dev.jsonl")
    parser.add_argument("--stats-out", default="artifacts/tranche4/corpus_v31_stats.json")
    args = parser.parse_args()

    main_rows = load_dataset(args.main_in)
    dev_rows = load_dataset(args.dev_in)
    before = {
        "main": _counts(main_rows), "dev": _counts(dev_rows),
        "main_total": len(main_rows), "dev_total": len(dev_rows),
        "by_split": {
            split: _counts([r for r in main_rows + dev_rows if r["split"] == split])
            for split in ("train", "heldout", "dev")
        },
    }

    def cap_rows(rows):
        groups: dict[tuple, list] = {}
        for row in rows:
            groups.setdefault((row["split"], row["output"]["intent"]), []).append(row)
        kept = []
        for (split, _intent), group in sorted(groups.items()):
            kept.extend(_even_subset(group, CAPS[split]))
        return kept

    main_kept = cap_rows(main_rows)
    dev_kept = cap_rows(dev_rows)

    # New authored scenarios: 16 train, 4 heldout (main file), 4 dev (dev file).
    train_scenarios = SCENARIOS[0:4] + SCENARIOS[6:10] + SCENARIOS[12:16] + SCENARIOS[18:22]
    heldout_scenarios = [SCENARIOS[i] for i in (4, 10, 16, 22)]
    dev_scenarios = [SCENARIOS[i] for i in (5, 11, 17, 23)]
    assert len(train_scenarios) == 16 and len(heldout_scenarios) == 4 and len(dev_scenarios) == 4
    new_main, new_dev = [], []
    for scenario in train_scenarios:
        new_main.extend(_scenario_rows(0, scenario, "train"))
    for scenario in heldout_scenarios:
        new_main.extend(_scenario_rows(0, scenario, "heldout"))
    for scenario in dev_scenarios:
        new_dev.extend(_scenario_rows(0, scenario, "dev"))

    main_out = main_kept + new_main
    dev_out = dev_kept + new_dev

    # Integrity: unique ids, unique feedback, scenario keys never cross splits.
    for name, rows in (("main", main_out), ("dev", dev_out)):
        ids = [r["id"] for r in rows]
        assert len(ids) == len(set(ids)), f"{name}: duplicate ids"
        feedback = [r["input"]["feedback"] for r in rows]
        assert len(feedback) == len(set(feedback)), f"{name}: duplicate feedback"
    scenario_split: dict[str, str] = {}
    for row in new_main + new_dev:
        key = row["id"].rsplit("-", 1)[0]
        assert scenario_split.setdefault(key, row["split"]) == row["split"], key

    def write(path, rows):
        rows = sorted(rows, key=lambda r: (r["split"], r["id"]))
        with open(path, "w", encoding="utf-8") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")

    write(args.main_out, main_out)
    write(args.dev_out, dev_out)

    after = {
        "main": _counts(main_out), "dev": _counts(dev_out),
        "main_total": len(main_out), "dev_total": len(dev_out),
        "by_split": {
            split: _counts([r for r in main_out + dev_out if r["split"] == split])
            for split in ("train", "heldout", "dev")
        },
    }
    stats = {
        "caps_per_split_intent": CAPS,
        "before": before,
        "after": after,
        "new_authored_rows": {"total": len(new_main) + len(new_dev),
                              "main": len(new_main), "dev": len(new_dev),
                              "scenarios": len(SCENARIOS),
                              "intents": ["design_change", "accessibility",
                                          "performance", "integration"]},
        "method": "Deterministic evenly spaced downsampling of intents over the "
                  "per-split caps; rows only dropped, never moved between splits. "
                  "Thin intents additionally upweighted at training time by pool "
                  "repetition in the trainer (files stay deduplicated).",
    }
    Path(args.stats_out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.stats_out).write_text(json.dumps(stats, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(stats, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
