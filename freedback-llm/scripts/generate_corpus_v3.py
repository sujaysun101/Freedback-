#!/usr/bin/env python3
"""Tranche 3 corpus generator for Freedback: new scenario families.

Tranche 2 (scripts/generate_synthetic.py) saturated: 42 domains x ~54
archetypes, 4,000 rows, seed held-out loss best at step 100 then rising.
This generator is NOT that generator cranked up. It uses new scenario
families (offline sync loss, concurrent-edit overwrites, approval chains
stalling on leave, expiring save-and-resume links, placeholder tokens
rendering raw, account merging, expiring licences, and similar), new
industries, and surface transforms tranche 2 did not have: typo noise,
voice-to-text garble (fillers, homophones, run-ons), terse / rambling /
angry / polite / formal tones, deliberately vague items whose gold
output carries clarifying questions, missing information and low
confidence, and conflicting requests whose gold output keeps both
tasks and asks which instruction takes precedence.

Split contract (checked against src/freedback_llm/data.py):
load_dataset only accepts split values "train" and "heldout" and rows
with exactly id/split/input/output keys. So:
- data/corpus_v3.jsonl holds split=train and split=heldout rows only
  and is loadable by load_dataset.
- Dev rows carry split="dev" and live in a SEPARATE file,
  data/corpus_v3_dev.jsonl, precisely because load_dataset would
  reject them. They follow the same row shape otherwise.
- The scenario key cannot be an extra row key (schema forbids it), so
  it is encoded in the id: v3-<split>-<scenario_key>-r<variant>.
  Scenario-disjointness is therefore checkable from the ids alone:
  one scenario key is generated once, assigned to exactly one split,
  and every surface variant of it stays in that split.

Guarantees enforced here:
- deterministic for a fixed --seed; no external calls, no private or
  scraped data; every row is synthetic template data and input.source
  starts with "synthetic_v3_" and names the surface transform
- feedback strings are unique across the corpus and against every
  seed row in data/seed_sft.jsonl (all splits, exact and normalized)
- no held-out seed scenario vocabulary appears in any row (blocklist
  below: tranche 2's list plus the other topics in the 12 held-out
  seed examples: bread/preorders, tracked changes, school holidays,
  plane wifi, substitutions, pet grooming, appointment reminders,
  basement job sites)
- every output validates against freedback_llm.schema and stays
  inside the data/dataset_schema.json vocabularies
- outputs are kept short (feedback and output caps below) so rows fit
  the 512-token context; stats record the max token length measured
  with the tranche 2 tokenizer when it is present

Example:
    PYTHONPATH=src python3 scripts/generate_corpus_v3.py \
        --out data/corpus_v3.jsonl --dev-out data/corpus_v3_dev.jsonl \
        --stats-out artifacts/tranche3/dataset_stats.json
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from freedback_llm.schema import validate_translate_output, validate_translate_request  # noqa: E402

INTENTS = (
    "accessibility", "bug_report", "content_update", "design_change",
    "feature_request", "integration", "performance", "ux_improvement",
)
TASK_TYPES = (
    "accessibility", "backend", "bug_fix", "content",
    "frontend", "performance", "ui_change",
)
PRIORITIES = ("low", "medium", "high", "urgent")

# Tranche 2's blocklist, extended with the remaining topics of the 12
# held-out seed examples in data/seed_sft.jsonl (split=heldout).
HELDOUT_BLOCKLIST = (
    # tranche 2 list
    "dental", "bakery", "redline", "music lesson", "single sign-on",
    "sso", "itinerary", "oat milk", "punch list", "groomer",
    "unsubscribe", "freezer", "step-free", "museum", "wheelchair",
    "grocery", "cold storage",
    # extensions from the same 12 held-out seed scenarios
    "bread", "preorder", "pre-order", "tracked changes",
    "school holidays", "plane wifi", "substitutions", "pet grooming",
    "appointment reminders", "reminder text", "basement",
)

TRANSFORMS = (
    "clean", "terse", "rambling", "angry", "polite", "formal",
    "typo", "voice", "vague", "conflicting",
)

# (product, context, users, components, things) -- industries and client
# types that tranche 2's 42 domains did not cover, or covered in a
# different role. Slots: {user} {component} {things} {product}.
DOMAINS = [
    ("clinic admin portal", "Admin portal for a multi-site outpatient clinic group handling scheduling and billing.", "front desk staff", ["schedule board", "patient list", "billing queue", "referral page", "staff roster"], ["appointments", "referrals", "claims"]),
    ("legal ops tracker", "Matter tracker for a small law firm operations team with deadlines and document folders.", "paralegals", ["matter list", "deadline board", "document folder", "client page", "billing page"], ["matters", "deadlines", "documents"]),
    ("school admin system", "Admin system for a school district office handling enrolment and family messages.", "office staff", ["enrolment list", "family page", "message board", "bus roster", "forms queue"], ["enrolments", "families", "forms"]),
    ("hotel front desk system", "Front desk system for a small hotel group with arrivals, departures, and folios.", "front desk agents", ["arrivals board", "guest page", "folio page", "room board", "request list"], ["reservations", "guests", "requests"]),
    ("freight dispatch board", "Dispatch board for a regional freight carrier assigning loads to drivers.", "dispatchers", ["load board", "driver list", "route page", "dock schedule", "invoice page"], ["loads", "drivers", "routes"]),
    ("retail ops hub", "Operations hub for a chain of small retail stores with staff rotas and stock counts.", "store managers", ["rota page", "store list", "count page", "task board", "supplier page"], ["rotas", "stores", "counts"]),
    ("finance ops console", "Operations console for a finance team reconciling payouts and approvals.", "finance staff", ["payout queue", "approval list", "account page", "report page", "vendor list"], ["payouts", "approvals", "vendors"]),
    ("volunteer portal", "Portal for a nonprofit coordinating volunteers, shifts, and donor messages.", "coordinators", ["shift board", "volunteer list", "campaign page", "message page", "donor list"], ["shifts", "volunteers", "campaigns"]),
    ("trades job scheduler", "Job scheduler for a trades company sending crews to customer sites.", "schedulers", ["job board", "crew list", "customer page", "quote page", "calendar view"], ["jobs", "crews", "quotes"]),
    ("creator studio", "Content studio for independent creators publishing posts and selling downloads.", "creators", ["post list", "audience page", "sales page", "media library", "payout page"], ["posts", "downloads", "followers"]),
    ("SaaS admin console", "Admin console for a B2B SaaS product with workspaces, roles, and usage reports.", "workspace admins", ["workspace list", "member page", "usage chart", "billing page", "audit page"], ["workspaces", "members", "reports"]),
    ("seller hub", "Seller hub for a marketplace where small shops manage listings and orders.", "sellers", ["listing list", "order page", "payout page", "message inbox", "review page"], ["listings", "orders", "payouts"]),
    ("IT service desk", "Internal service desk for a company IT team handling requests and assets.", "IT staff", ["request queue", "asset list", "employee page", "knowledge page", "change board"], ["requests", "assets", "changes"]),
    ("salon booking system", "Booking system for a chain of hair salons with stylists and chairs.", "receptionists", ["booking board", "stylist list", "client page", "till page", "reminder page"], ["bookings", "clients", "stylists"]),
    ("childcare admin app", "Admin app for a childcare provider handling registers and parent messages.", "centre staff", ["register page", "child profile", "parent messages", "fee page", "staff board"], ["registers", "children", "fees"]),
    ("leasing portal", "Leasing portal for a property firm handling applications and maintenance.", "leasing agents", ["application list", "unit page", "tenant page", "maintenance board", "lease page"], ["applications", "tenants", "leases"]),
    ("city services portal", "Portal for a city services team handling permits and resident requests.", "case workers", ["case list", "permit page", "resident page", "inspection board", "payment page"], ["cases", "permits", "inspections"]),
    ("co-op manager", "Manager for a farming co-op tracking member orders and equipment bookings.", "co-op staff", ["order board", "member list", "equipment page", "delivery page", "account page"], ["orders", "members", "deliveries"]),
    ("factory quality tracker", "Quality tracker for a small factory logging checks and defects.", "quality staff", ["check list", "batch page", "defect board", "line page", "report page"], ["batches", "checks", "defects"]),
    ("staffing planner", "Planner for an events staffing agency matching workers to shifts.", "planners", ["shift board", "worker list", "client page", "timesheet page", "message page"], ["shifts", "workers", "timesheets"]),
    ("moving planner", "Planner for a moving company quoting and scheduling household moves.", "move coordinators", ["move board", "quote page", "crew list", "customer page", "route page"], ["moves", "quotes", "crews"]),
    ("car share app", "Car share app for members booking shared cars by the hour.", "members", ["car map", "booking page", "trip page", "account page", "damage report"], ["cars", "bookings", "trips"]),
    ("subscription box manager", "Manager for a subscription box company handling boxes and renewals.", "operations staff", ["box list", "subscriber page", "renewal queue", "stock page", "offer page"], ["boxes", "subscribers", "renewals"]),
    ("vet practice system", "Practice system for a veterinary group with visits and lab results.", "practice staff", ["visit board", "animal record", "lab page", "billing page", "rota page"], ["visits", "animals", "results"]),
]

DOMAIN_KEYS = [
    "clinic-admin", "legal-ops", "school-admin", "hotel-desk", "freight",
    "retail-ops", "finance-ops", "volunteer", "trades", "creator",
    "saas-admin", "seller-hub", "it-desk", "salon", "childcare",
    "leasing", "city-services", "co-op", "factory-qa", "staffing",
    "moving", "car-share", "sub-box", "vet-practice",
]


def F(key, intent, task_type, alt_types, priorities, feedback, summary,
      title, description, criteria, question, missing):
    return {
        "key": key, "intent": intent, "type": task_type,
        "alt_types": alt_types, "priorities": priorities,
        "feedback": feedback, "summary": summary, "title": title,
        "description": description, "criteria": criteria,
        "question": question, "missing": missing,
    }


# NEW scenario families. None of these is a tranche 2 archetype, and the
# wording avoids every blocklisted held-out seed topic.
FAMILIES = [
    F("offline-work-vanishes", "bug_report", "bug_fix", ["backend"], ("high", "urgent"),
      ["Entries {user} make on the {component} with no signal are gone when the connection comes back.",
       "Offline changes to {things} never sync, they just disappear for {user}.",
       "Work done offline on the {component} vanishes instead of uploading later."],
      "Offline changes on the {component} are lost on reconnect.",
      "Queue offline changes until they sync",
      "Store changes made offline on the {component} in a local queue, sync them when the connection returns, and show anything still waiting.",
      ["Offline changes survive a reconnect", "Pending items show as waiting to sync", "Sync conflicts are flagged, not dropped"],
      "How long are users typically offline?", "Typical offline duration"),
    F("two-editors-overwrite", "bug_report", "bug_fix", ["frontend"], ("high", "urgent"),
      ["When two of us edit the same record, whoever saves second wipes the other person's work on {things}.",
       "My colleague and I keep overwriting each other on the {component} with no warning.",
       "Simultaneous edits to {things} silently replace each other."],
      "Concurrent edits overwrite each other silently.",
      "Warn on concurrent edits",
      "Detect when a record changed since it was opened, warn before overwriting, and show both versions so {user} can merge.",
      ["Saving over a newer version warns first", "Both versions can be compared", "No edit is lost without a choice"],
      "Should records lock while being edited?", "Locking or merging preference"),
    F("approval-stalls-on-leave", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["Approvals for {things} sit for weeks when the approver is on leave, nobody else can act.",
       "Can approvals move to a stand-in when someone is away? {things} pile up.",
       "One person being away freezes the whole approval chain for {things}."],
      "Approvals stall when the approver is away.",
      "Allow delegated approvals during leave",
      "Let approvers name a delegate for a date range so {things} keep moving, and record that the delegate acted.",
      ["A delegate can approve during leave", "Delegated actions are recorded as such", "Delegation ends on the set date"],
      "Who may delegate approvals?", "Delegation rules"),
    F("resume-link-expires", "bug_report", "bug_fix", ["frontend"], ("medium", "high"),
      ["The save and resume link for the {component} form dies after a day and {user} start over.",
       "{user} come back to finish {things} and the resume link says expired almost immediately.",
       "Resume links expire way too fast for a form people finish over a week."],
      "Save-and-resume links expire too quickly.",
      "Extend and explain resume links",
      "Extend resume link lifetime for the {component}, warn before expiry, and let {user} request a fresh link without losing saved answers.",
      ["Resume links last the agreed period", "Expiry is warned in advance", "A fresh link restores saved answers"],
      "How long should resume links last?", "Resume link lifetime"),
    F("raw-placeholder-tokens", "bug_report", "bug_fix", ["backend", "content"], ("medium", "high"),
      ["Messages from the {component} literally say hello first-name in braces, the merge fields are broken.",
       "{user} received a message with raw placeholder text where their name should be.",
       "Personalisation tokens in {things} messages render as raw codes."],
      "Merge placeholders render as raw text in messages.",
      "Fix placeholder rendering in messages",
      "Find why merge fields in messages from the {component} render raw, block sending when a field is empty, and preview with real sample data.",
      ["No message sends with raw placeholders", "Empty fields block or fall back cleanly", "Preview uses realistic sample data"],
      "Which message template showed it first?", "Affected template"),
    F("merge-two-accounts", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["Some {user} ended up with two accounts and their {things} are split across both.",
       "Can we merge duplicate accounts for the same person? Their history is in two places.",
       "People sign up twice and then cannot see all their {things} in one account."],
      "One person has two accounts with split history.",
      "Add account merging",
      "Let staff merge two accounts for the same person, moving {things} and history to the surviving account after a confirmation summary.",
      ["History moves to one account", "A summary shows before merging", "The merged account can still sign in"],
      "What proves both accounts are the same person?", "Identity check for merging"),
    F("licence-expiry-unflagged", "feature_request", "backend", ["frontend"], ("medium", "high", "urgent"),
      ["We only learn a certificate for {things} expired when an inspector asks, nothing flags it.",
       "Expiring licences sit in the {component} with no warning until they lapse.",
       "Can the system warn us before qualifications tied to {things} run out?"],
      "Expiring certificates and licences are not flagged.",
      "Add expiry warnings for certificates",
      "Track expiry dates on the {component}, warn owners 30 and 7 days ahead, and list everything expired in one view.",
      ["Warnings arrive 30 and 7 days ahead", "Expired items list in one view", "Renewed dates clear the warning"],
      "Which certificates matter most?", "Certificate types to track"),
    F("badge-count-stuck", "bug_report", "bug_fix", ["frontend"], ("low", "medium"),
      ["The badge on the {component} says 9 unread forever, even after {user} read everything.",
       "Unread counts for {things} never clear, so {user} ignore the badge now.",
       "The counter on the {component} does not match what is actually unread."],
      "Unread badge counts never clear.",
      "Fix unread badge counts",
      "Recompute the {component} badge from actual unread {things}, clear it when the last item is read, and resync it across devices.",
      ["Badge matches the unread list", "Reading the last item clears it", "Counts agree across devices"],
      "Is it wrong on all devices or one?", "Where the count is wrong"),
    F("thread-replies-split", "bug_report", "bug_fix", ["backend"], ("medium", "high"),
      ["Replies about the same case land as brand new threads in the {component} and history fragments.",
       "One conversation about {things} becomes four separate threads for {user}.",
       "Email replies lose the thread and start fresh conversations on the {component}."],
      "Replies split one conversation into many threads.",
      "Keep replies in the original thread",
      "Match replies to the original conversation using headers and case references so {things} history stays in one thread.",
      ["Replies join the original thread", "History reads in order", "Genuinely new topics still start new threads"],
      "Do replies arrive from email, the form, or both?", "Reply channels"),
    F("test-data-in-live-reports", "bug_report", "bug_fix", ["backend"], ("high", "urgent"),
      ["Practice entries and test records are counted in the live {component} reports.",
       "Reports on {things} include our training examples, so the numbers are inflated.",
       "Test mode data leaks into the real totals on the {component}."],
      "Test records are counted in live reports.",
      "Exclude test records from live reports",
      "Mark test and training records, exclude them from live {component} reports, and show a separate test view for practice.",
      ["Live reports exclude test records", "Test data is clearly labelled", "Historical reports can be recalculated"],
      "How are test records created today?", "How test data enters"),
    F("draft-visible-to-clients", "bug_report", "bug_fix", ["backend", "frontend"], ("high", "urgent"),
      ["Clients can see draft versions of {things} before we finish them, it caused a row this week.",
       "Unfinished drafts on the {component} are visible to the people they are about.",
       "Saving a draft of {things} publishes it, there is no private stage."],
      "Drafts are visible to clients before release.",
      "Make drafts private until released",
      "Keep drafts of {things} visible only to staff, add an explicit release action, and show release state clearly on the {component}.",
      ["Drafts are staff only", "Release is an explicit action", "Clients see only released versions"],
      "Who should be able to release?", "Release permissions"),
    F("units-mixed-up", "ux_improvement", "frontend", ["content"], ("medium", "high"),
      ["Distances on the {component} flip between miles and kilometres and {user} misjudge trips.",
       "Weights for {things} show in pounds for some {user} and kilos for others with no label.",
       "The {component} mixes measurement units and never says which one a number uses."],
      "Measurement units are mixed and unlabelled.",
      "Label and honour unit preferences",
      "Store a unit preference per user, label every measurement on the {component}, and convert {things} values consistently.",
      ["Every measurement shows its unit", "User preference applies everywhere", "Stored values never change meaning"],
      "Which units do most users expect?", "Default unit system"),
    F("language-toggle-partial", "content_update", "content", ["frontend"], ("medium", "high"),
      ["Switching language translates the menus but the {things} content stays in English.",
       "Half the {component} changes language and half does not, {user} are confused.",
       "Our second language only covers buttons, not the actual content about {things}."],
      "Language switching translates only part of the screen.",
      "Complete the second-language coverage",
      "Inventory untranslated strings and content on the {component}, translate the {things} content, and flag anything still missing.",
      ["Main content translates, not just menus", "Missing strings are listed for translation", "Language choice persists"],
      "Which language pair matters first?", "Priority language pair"),
    F("rtl-layout-breaks", "accessibility", "accessibility", ["frontend", "ui_change"], ("medium", "high"),
      ["In right-to-left languages the {component} charts and tables read backwards wrongly.",
       "The mirrored layout breaks the {things} table for our Arabic-speaking {user}.",
       "Right-to-left mode flips things that should not flip on the {component}."],
      "Right-to-left layout mirrors the wrong elements.",
      "Fix right-to-left layout rules",
      "Apply mirroring rules per element type on the {component} so text and navigation mirror but charts and media controls do not.",
      ["Text and navigation mirror correctly", "Charts keep their axis direction", "Media controls stay usable"],
      "Which screens are worst in RTL?", "Worst RTL screens"),
    F("kiosk-timeout-mid-read", "ux_improvement", "frontend", ["ui_change"], ("medium", "high"),
      ["The check-in screen on the {component} resets while people are still reading the questions.",
       "{user} get timed out mid check-in and have to start the {things} questions again.",
       "The kiosk idle timer is so short that slower readers lose their place."],
      "Check-in times out while people are still reading.",
      "Make the timeout activity aware",
      "Reset the {component} idle timer on any interaction, warn before resetting, and keep answers entered so far.",
      ["Any interaction resets the timer", "A warning shows before reset", "Entered answers are kept"],
      "How long do people need per screen?", "Reading time needed"),
    F("shared-room-double-booked", "bug_report", "bug_fix", ["backend"], ("high", "urgent"),
      ["Two teams booked the same room through the {component} for the same hour again.",
       "Shared resources for {things} can be double booked, the system never checks.",
       "Overlapping bookings for the same space both succeed on the {component}."],
      "Shared rooms and equipment can be double booked.",
      "Block overlapping resource bookings",
      "Check for overlaps when a shared resource is booked on the {component}, refuse clashes with the conflicting time shown, and suggest free slots.",
      ["Overlapping bookings are refused", "The clash is explained", "Free alternatives are suggested"],
      "Which resources clash most often?", "Most contested resources"),
    F("dst-recurring-drift", "bug_report", "bug_fix", ["backend"], ("medium", "high"),
      ["Weekly recurring {things} shifted an hour after the clocks changed and nobody noticed for days.",
       "Recurring entries on the {component} drift when daylight saving starts.",
       "After the time change, standing bookings for {things} are all an hour out."],
      "Recurring entries drift at daylight saving changes.",
      "Anchor recurring entries to local time",
      "Store recurring {things} as local wall-clock times with a zone, and verify the series across both clock changes each year.",
      ["Series keep local time across clock changes", "Both yearly transitions are tested", "Existing drifted series can be repaired"],
      "Which series drifted this time?", "Affected recurring series"),
    F("night-shift-lockout", "bug_report", "bug_fix", ["backend"], ("high", "urgent"),
      ["Night shift {user} get locked out of the {component} because access hours end at midnight.",
       "Staff working overnight lose access to {things} partway through their shift.",
       "Time-based access rules cut across shifts that run past midnight."],
      "Access hours lock out overnight staff.",
      "Support shifts that cross midnight",
      "Allow access windows that span midnight on the {component} and test them against real shift patterns for {things}.",
      ["Overnight windows work end to end", "Shift patterns are tested", "Access still ends at window close"],
      "What are the real shift patterns?", "Shift pattern details"),
    F("account-recovery-lost-device", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["When {user} lose the phone with their login codes, there is no way back into the {product}.",
       "Replacing a phone locks people out of {things} completely, support cannot help.",
       "Can we add a recovery path for lost authentication devices?"],
      "No recovery path when an authentication device is lost.",
      "Add a verified account recovery path",
      "Add an identity-checked recovery flow for the {product} that restores access to {things} and logs every recovery for admins.",
      ["Recovery verifies identity first", "Recoveries are logged", "Old codes stop working after recovery"],
      "What identity proof can support check?", "Acceptable identity proof"),
    F("invite-sent-to-wrong-segment", "bug_report", "bug_fix", ["backend"], ("high", "urgent"),
      ["A bulk invite for {things} went to the wrong list segment and confused hundreds of {user}.",
       "The {component} sent invitations to people who should never have got them.",
       "Segment filters for invites are applied wrong and nobody can preview the real list."],
      "Bulk invites went to the wrong segment.",
      "Preview and confirm invite segments",
      "Show the exact recipient count and a sample before sending invites from the {component}, and require confirmation for large sends.",
      ["Recipients can be previewed", "Large sends need confirmation", "Sent batches can be audited"],
      "How did the wrong segment get chosen?", "What went wrong in selection"),
    F("preview-differs-from-sent", "bug_report", "bug_fix", ["content", "frontend"], ("medium", "high"),
      ["The message preview on the {component} looks fine but the sent version loses its formatting.",
       "What {user} receive does not match the preview for {things} messages.",
       "Line breaks vanish between preview and sending on the {component}."],
      "Sent messages do not match their preview.",
      "Make preview match the sent message",
      "Render the {component} preview through the same pipeline as sending, and add a send-to-self test that shows the real output.",
      ["Preview uses the sending pipeline", "A test send shows real formatting", "Known differences are listed"],
      "Which client shows it worst?", "Worst receiving client"),
    F("file-preview-forced-download", "feature_request", "frontend", ["backend"], ("low", "medium"),
      ["{user} must download every file on the {component} just to glance at it.",
       "There is no preview for common files attached to {things}, everything is a download.",
       "Checking one page of an attachment means saving it locally first."],
      "Attachments cannot be previewed in place.",
      "Add in-place file previews",
      "Render previews for common file types attached to {things} inside the {component}, with download still available.",
      ["Common types preview in place", "Download still works", "Preview failures fall back gracefully"],
      "Which file types matter most?", "Priority file types"),
    F("version-compare-missing", "feature_request", "frontend", ["backend"], ("medium", "high"),
      ["{user} cannot compare two versions of a record on the {component} to see what changed.",
       "Version history exists for {things} but shows no differences, just dates.",
       "Reviewing changes means opening two versions side by side manually."],
      "Version history shows no differences.",
      "Add version comparison",
      "Add a side-by-side difference view for versions of {things} on the {component} highlighting added, removed, and changed fields.",
      ["Two versions can be compared", "Changed fields are highlighted", "Unchanged fields can be hidden"],
      "Which record types need it first?", "Priority record types"),
    F("comment-on-part-not-whole", "feature_request", "frontend", ["backend"], ("low", "medium"),
      ["Comments on the {component} attach to the whole record when they are about one line of {things}.",
       "{user} quote the section they mean because comments cannot point at it.",
       "Can comments anchor to a specific field or paragraph?"],
      "Comments cannot point at a specific part.",
      "Anchor comments to fields",
      "Let {user} attach a comment to a specific field or section of {things} on the {component} and jump from the comment to that spot.",
      ["Comments can anchor to a field", "Clicking a comment jumps to its anchor", "Whole-record comments still work"],
      "Which sections get commented on most?", "Most commented sections"),
    F("conditional-fields-irrelevant", "ux_improvement", "frontend", ["ui_change"], ("medium", "high"),
      ["The {component} form asks follow-up questions that do not apply after {user} pick No.",
       "Irrelevant fields for {things} stay visible and people answer them anyway.",
       "Conditional questions show for everyone, making the form look twice as long."],
      "Irrelevant conditional fields stay visible.",
      "Show fields only when they apply",
      "Drive the {component} form from the earlier answers so follow-ups for {things} appear only when relevant, keeping saved answers when toggling back.",
      ["Irrelevant fields hide", "Answers survive toggling", "Required checks match visible fields"],
      "Which question branches confuse people?", "Confusing branches"),
    F("dependent-list-stale", "bug_report", "bug_fix", ["frontend"], ("medium", "high"),
      ["Changing the first dropdown on the {component} leaves last time options in the second one.",
       "The second list for {things} shows choices from the previous selection.",
       "{user} can pick combinations on the {component} that do not exist."],
      "Dependent dropdowns keep stale options.",
      "Refresh dependent dropdown options",
      "Reload the second dropdown whenever the first changes on the {component}, clear invalid selections, and say why a choice was removed.",
      ["Options refresh on change", "Invalid selections are cleared with a note", "Impossible combinations cannot submit"],
      "Which dropdown pair breaks?", "Affected dropdown pair"),
    F("address-unit-wrong", "bug_report", "bug_fix", ["frontend", "backend"], ("medium", "high"),
      ["Address suggestions on the {component} keep dropping the flat or unit number for {things}.",
       "{user} pick their address and the unit disappears, deliveries go to the wrong door.",
       "Autocomplete fills the street but loses the apartment for {things} records."],
      "Address autocomplete drops unit numbers.",
      "Preserve unit numbers from autocomplete",
      "Carry the unit or flat number through autocomplete selection on the {component} into the saved address for {things}, and show it in confirmation.",
      ["Unit numbers survive selection", "Confirmation shows the full address", "Manual entry still works"],
      "Which buildings are affected?", "Example affected addresses"),
    F("badge-of-trust-missing", "content_update", "content", ["frontend"], ("low", "medium"),
      ["The {component} never shows our accreditations, so {user} ask if we are qualified at all.",
       "Certificates and memberships we hold appear nowhere near {things}.",
       "Proof of credentials is buried in a PDF nobody opens."],
      "Credentials are not visible where decisions happen.",
      "Show verified credentials on the page",
      "Show current accreditations beside {things} on the {component} with dates, using only verified credentials the team supplies.",
      ["Only verified credentials appear", "Dates are current", "Expired credentials are removed"],
      "Which credentials are verified?", "Verified credential list"),
    F("status-names-differ", "content_update", "content", ["frontend"], ("medium", "high"),
      ["Customers see a status word on the {component} that staff never use, so calls start with confusion.",
       "The public name for a stage of {things} differs from the internal name.",
       "Status labels for {things} mean one thing to us and another to {user}."],
      "Customer and staff status names differ.",
      "Align status names everywhere",
      "Publish one status vocabulary for {things}, show it in the {component} and staff tools, and add a plain explanation of each stage.",
      ["One vocabulary is used everywhere", "Each stage has a plain explanation", "Old names no longer appear"],
      "Which status causes the most calls?", "Most confusing status"),
    F("promo-applies-twice", "bug_report", "bug_fix", ["backend"], ("high", "urgent"),
      ["A discount code for {things} can be applied twice on the {component} and stacks with itself.",
       "{user} found that re-entering the same code doubles the discount.",
       "Promo codes are not checked for repeat use at checkout on the {component}."],
      "The same promo code can be applied twice.",
      "Prevent repeat promo application",
      "Track applied codes per order on the {component}, refuse a second use of the same code, and show the discount breakdown.",
      ["One code applies once per order", "Repeat attempts are refused politely", "Discount breakdown is visible"],
      "Should any codes be allowed to stack?", "Stacking policy"),
    F("loyalty-expiry-no-warning", "ux_improvement", "backend", ["frontend"], ("medium", "high"),
      ["Points for {things} expire silently and {user} only find out at the till.",
       "Nobody warns {user} before their balance expires, it feels like theft to them.",
       "Expiry dates exist in the {component} but are never surfaced to {user}."],
      "Loyalty points expire without warning.",
      "Warn before points expire",
      "Show the expiry date and amount on the {component}, and message {user} 30 days before points for {things} lapse.",
      ["Expiry is visible on the account", "A 30 day warning is sent", "Expired amounts are explained"],
      "How far ahead should we warn?", "Warning lead time"),
    F("signature-pad-too-small", "ux_improvement", "frontend", ["ui_change"], ("medium", "high"),
      ["The signature box on the {component} is tiny on phones and signatures come out as scribbles.",
       "{user} cannot sign properly for {things} on a small screen.",
       "Signing means squeezing a full name into a postage stamp."],
      "The signature area is too small on phones.",
      "Enlarge the signature area",
      "Give signing a full-width panel on the {component} with a clear and retry action, and confirm the saved signature for {things} is legible.",
      ["Signing uses the full width on phones", "Clear and retry are available", "Saved signatures are legible"],
      "Is signing done on phones or tablets mainly?", "Main signing device"),
    F("consent-prechecked", "content_update", "content", ["frontend"], ("medium", "high"),
      ["The marketing consent box on the {component} arrives already ticked and {user} notice.",
       "Optional extras for {things} are pre-selected, which people call sneaky.",
       "Consent choices should start empty, ours start chosen."],
      "Consent and extras arrive pre-selected.",
      "Start consent choices unticked",
      "Make consent and optional extras on the {component} start unticked, keep the wording plain, and record the choice made for {things}.",
      ["Nothing optional starts ticked", "Wording is plain", "Choices are recorded"],
      "Which extras are pre-selected today?", "Pre-selected options"),
    F("privacy-choices-reset", "bug_report", "bug_fix", ["backend"], ("medium", "high"),
      ["Every update resets the privacy choices {user} made on the {component} back to defaults.",
       "People set sharing preferences for {things} and find them switched back on later.",
       "Opt-outs do not survive app updates, {user} are losing trust."],
      "Privacy choices reset after updates.",
      "Persist privacy choices across updates",
      "Store privacy choices for {things} server side, carry them through updates, and show {user} a summary after each update.",
      ["Choices survive updates", "A post-update summary shows settings", "Changes require explicit action"],
      "Which choices reset most often?", "Resetting choices"),
    F("own-data-download", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["{user} asking for a copy of their own data wait weeks because it is a manual job.",
       "Can people download their {things} history themselves from the {component}?",
       "Data requests are handled by email and spreadsheet, slowly."],
      "Getting a copy of your own data is manual and slow.",
      "Add self-serve data download",
      "Let {user} request and download a copy of their {things} data from the {component} after identity checks, with a clear delivery time.",
      ["Requests are self-serve", "Identity is checked first", "Delivery time is stated up front"],
      "What formats should the download use?", "Download formats"),
    F("deleted-account-orphans", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["Deleting an account leaves its shared {things} ownerless and nobody can edit them.",
       "When someone leaves, their shared records on the {component} are stuck.",
       "There is no handover step when an account for {things} is closed."],
      "Closed accounts leave shared records ownerless.",
      "Hand over records before account closure",
      "Require an ownership handover for shared {things} before an account closes on the {component}, listing anything left unassigned.",
      ["Handover is required before closure", "Unassigned items are listed", "New owners get full access"],
      "Who should receive handovers by default?", "Default handover owner"),
    F("profile-switch-mixes-alerts", "bug_report", "bug_fix", ["frontend", "backend"], ("medium", "high"),
      ["Switching between two profiles on the {component} mixes up alerts for {things}.",
       "Parents see alerts for the wrong child profile after switching.",
       "Alerts from one profile appear while {user} are in another."],
      "Profile switching mixes alerts between profiles.",
      "Scope alerts to the active profile",
      "Scope alerts and lists on the {component} to the active profile, and make the active profile unmistakable in the header.",
      ["Alerts match the active profile", "Active profile is clearly shown", "Switching refreshes all lists"],
      "How many profiles do people switch between?", "Profiles per account"),
    F("wrong-location-defaults", "bug_report", "bug_fix", ["frontend", "backend"], ("medium", "high"),
      ["Staff who work at two sites see the wrong site's {things} by default on the {component}.",
       "The {component} opens on last week's location and {user} act on the wrong list.",
       "Location defaults follow the device, not the person's rota."],
      "Multi-site staff get the wrong location by default.",
      "Default to the rostered location",
      "Default the {component} to the site {user} are rostered at today, label the active site prominently, and confirm before acting on another site's {things}.",
      ["Default matches today's rota", "Active site is labelled", "Cross-site actions ask first"],
      "Should the default follow rota or last used?", "Default rule preference"),
    F("checklist-sync-scrambles", "bug_report", "bug_fix", ["backend"], ("medium", "high"),
      ["Checklist order for {things} scrambles every time the {component} syncs.",
       "Steps on the {component} reorder themselves and crews miss items.",
       "One person's completed checklist shows as everyone's on the {component}."],
      "Checklists scramble or share state after sync.",
      "Fix checklist ordering and ownership",
      "Store checklist order and completion per person for {things}, sync both reliably, and show whose checklist is on screen.",
      ["Order survives sync", "Completion is per person", "Owner is shown on screen"],
      "Are checklists shared or personal?", "Checklist ownership model"),
    F("photo-notes-vanish", "bug_report", "bug_fix", ["frontend", "backend"], ("medium", "high"),
      ["Notes drawn on photos of {things} disappear when the photo is saved on the {component}.",
       "Annotations {user} add to inspection photos are gone the next day.",
       "Marked-up photos revert to the original after saving."],
      "Photo annotations disappear on save.",
      "Save photo annotations with the photo",
      "Persist annotations as part of the saved photo record for {things} on the {component}, and keep the original available separately.",
      ["Annotations survive saving", "Originals stay available", "Edits show who made them"],
      "Do annotations need to be removable later?", "Annotation editing needs"),
    F("api-key-rotation", "feature_request", "backend", [], ("medium", "high"),
      ["Rotating an API key for the {product} means downtime because the old key dies instantly.",
       "Integrators cannot rotate keys for {things} without breaking their connection.",
       "Can old and new keys overlap for a day during rotation?"],
      "API key rotation forces downtime.",
      "Allow overlapping API key rotation",
      "Let admins issue a new key for the {product} while the old one stays valid for a set window, then retire it with a log entry.",
      ["New and old keys overlap briefly", "Retirement is logged", "Usage is shown per key"],
      "How long should keys overlap?", "Key overlap window"),
    F("api-errors-no-request-id", "ux_improvement", "backend", ["content"], ("low", "medium"),
      ["API errors for {things} give no reference, so support cannot find the failed call.",
       "Developers screenshot a generic error and we have nothing to search by.",
       "Failed calls on the {component} integration vanish without a traceable id."],
      "API errors carry no traceable reference.",
      "Add request ids to API errors",
      "Include a request id in every API error response for {things}, log it server side, and show it in the {component} error view.",
      ["Every error has a request id", "Ids can be searched in logs", "Support can find the failed call"],
      "How long are logs kept?", "Log retention period"),
    F("rate-limit-no-warning", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["Integrations hit the usage limit for {things} with no warning and stop dead.",
       "Can we warn at 80 percent of the limit before things break on the {component}?",
       "Nobody knows a limit is close until calls start failing."],
      "Usage limits hit with no advance warning.",
      "Warn before usage limits are hit",
      "Show usage against limits on the {component}, warn account admins at 80 percent, and include reset times in limit errors.",
      ["Usage is visible in the console", "Admins are warned at 80 percent", "Errors state when limits reset"],
      "Which limits matter most?", "Priority limits"),
    F("incident-followups-unassigned", "feature_request", "backend", ["frontend"], ("medium", "high"),
      ["After an incident report about {things}, the follow-up actions belong to nobody.",
       "Reports on the {component} close with actions listed but no owner or date.",
       "Lessons from incidents evaporate because follow-ups are not tracked."],
      "Incident follow-ups have no owner.",
      "Assign incident follow-up actions",
      "Require an owner and due date for each follow-up from an incident on the {component}, and chase overdue items weekly.",
      ["Every follow-up has an owner and date", "Overdue items are chased", "Closure needs all actions done or waived"],
      "Who reviews overdue follow-ups?", "Follow-up reviewer"),
    F("gift-balance-hidden", "ux_improvement", "frontend", ["content"], ("low", "medium"),
      ["{user} cannot see a gift balance on the {component} until the very last payment step.",
       "People ask support what is left on their card for {things} every day.",
       "Balances are hidden until checkout, which makes planning impossible."],
      "Gift balances are hidden until checkout.",
      "Show gift balances in the account",
      "Show the remaining gift balance and its expiry on the account and {component}, and apply it transparently at payment.",
      ["Balance shows in the account", "Expiry is visible", "Payment shows how balance was used"],
      "Do balances expire today?", "Gift balance expiry policy"),
    F("referral-credit-missing", "bug_report", "bug_fix", ["backend"], ("medium", "high"),
      ["Referral credit for {things} never arrives when the friend pays by phone instead of online.",
       "{user} refer people, the sale happens, and the credit on the {component} is missing.",
       "Referrals tracked on one channel do not credit on another."],
      "Referral credit is lost across channels.",
      "Credit referrals across channels",
      "Match referrals for {things} across online and phone orders, credit the referrer, and show pending and paid credits on the {component}.",
      ["Phone orders credit referrers", "Credit states are visible", "Disputes can be traced to an order"],
      "How long after payment should credit land?", "Credit timing"),
    F("backorder-split-confusing", "ux_improvement", "frontend", ["content"], ("medium", "high"),
      ["When part of an order for {things} is delayed, the {component} shows one tracking line and {user} panic.",
       "Split deliveries look like missing items to customers.",
       "Part-shipped orders read as complete on the {component} when they are not."],
      "Part-shipped orders look complete or lost.",
      "Show split deliveries separately",
      "Show each parcel for {things} separately on the {component} with its own status and expected date, and label the order part-shipped.",
      ["Each parcel has its own status", "Part-shipped is labelled", "Expected dates show per parcel"],
      "How often do orders split?", "Split order frequency"),
    F("driver-notes-not-passed", "integration", "backend", ["frontend"], ("medium", "high"),
      ["Delivery notes {user} add on the {component} never reach the driver's handheld.",
       "Gate codes and access notes for {things} stay in the office system.",
       "Drivers call the office for details that were typed in at booking."],
      "Delivery notes never reach drivers.",
      "Pass delivery notes to driver devices",
      "Send booking notes for {things} from the {component} to the driver device, require acknowledgement, and flag unacknowledged notes.",
      ["Notes appear on the driver device", "Acknowledgement is recorded", "Unacknowledged notes are flagged"],
      "Which notes are safety critical?", "Critical note types"),
    F("slow-approval-queue-load", "performance", "performance", ["backend"], ("medium", "high"),
      ["The approval queue on the {component} takes half a minute to open when {things} pile up.",
       "Monday mornings the queue for {things} is unusable, it loads so slowly.",
       "Approvers give up and work from email because the {component} queue crawls."],
      "The approval queue loads too slowly at volume.",
      "Speed up the approval queue",
      "Page the approval queue for {things}, load counts separately, and cache the approver's own list on the {component}.",
      ["Queue opens within two seconds", "Counts load separately", "Approver lists are cached safely"],
      "How many items queue on a bad Monday?", "Peak queue size"),
    F("report-export-stale-cache", "bug_report", "bug_fix", ["backend"], ("medium", "high"),
      ["Exported reports from the {component} quietly use yesterday's numbers for {things}.",
       "The export says today but the {things} figures are a day old.",
       "Nobody can tell the report cache is stale because no time is shown."],
      "Exports silently use stale cached numbers.",
      "Stamp and refresh report exports",
      "Show the data-as-of time on every export from the {component}, refresh before exporting when data changed, and warn when serving a cached copy.",
      ["Exports show data-as-of time", "Changed data triggers refresh", "Cached copies are labelled"],
      "How fresh must exports be?", "Freshness requirement"),
    F("help-search-no-results-page", "ux_improvement", "content", ["frontend"], ("low", "medium"),
      ["Help search on the {component} just says no results and leaves {user} stuck.",
       "When a help topic for {things} is missing, the page is a dead end.",
       "No suggestions, no contact route, nothing after a failed help search."],
      "Failed help searches are a dead end.",
      "Add helpful no-results help pages",
      "Show close matches, popular topics about {things}, and a contact route when help search on the {component} finds nothing.",
      ["Close matches are suggested", "Popular topics are listed", "A contact route is offered"],
      "Which topics are searched most?", "Top help searches"),
    F("onboarding-checklist-reset", "bug_report", "bug_fix", ["frontend", "backend"], ("medium", "high"),
      ["The getting-started checklist on the {component} resets and {user} lose their progress ticks.",
       "New {user} redo setup steps for {things} because the checklist forgets them.",
       "Checklist progress is stored in the browser and vanishes on a new device."],
      "Setup checklist progress resets between devices.",
      "Store checklist progress on the account",
      "Store setup progress for {things} on the account, sync it across devices, and let admins see completion on the {component}.",
      ["Progress survives device changes", "Admins can see completion", "Completed steps stay ticked"],
      "Which steps are mandatory?", "Mandatory setup steps"),
    F("quiet-hours-ignored", "ux_improvement", "backend", ["frontend"], ("medium", "high"),
      ["Alerts about {things} arrive at 2am despite quiet hours being set on the {component}.",
       "Non-urgent messages ignore the do-not-disturb window {user} configured.",
       "Quiet hours exist but only apply to one alert type."],
      "Quiet hours are ignored by most alert types.",
      "Apply quiet hours to all non-urgent alerts",
      "Apply the {component} quiet-hours window to every non-urgent alert about {things}, hold them until morning, and let true emergencies through.",
      ["Non-urgent alerts wait until morning", "Emergencies still arrive", "Held alerts deliver in one batch"],
      "What counts as an emergency alert?", "Emergency alert definition"),
    F("duplicate-alert-channels", "ux_improvement", "backend", ["frontend"], ("low", "medium"),
      ["One event about {things} triggers an email, a push, and an in-app alert all at once.",
       "{user} get the same alert three ways and have started ignoring all of them.",
       "Alert channels on the {component} are all-or-nothing per event."],
      "One event sends the same alert on every channel.",
      "Let users pick one channel per alert type",
      "Let {user} choose a single preferred channel per alert type for {things} on the {component}, defaulting to in-app only.",
      ["Channel is chosen per alert type", "One event alerts once", "Defaults are in-app only"],
      "Which alerts must stay multi-channel?", "Multi-channel exceptions"),
    F("two-step-enrollment-loop", "bug_report", "bug_fix", ["backend", "frontend"], ("high", "urgent"),
      ["Setting up the login code app loops {user} back to the start after they scan the code.",
       "Enrollment for extra login security never completes on the {component}.",
       "{user} scan, enter the code, and get asked to scan again forever."],
      "Two-step enrollment loops without completing.",
      "Fix two-step enrollment completion",
      "Trace the enrollment loop on the {component}, confirm completion once a valid code is entered, and show backup options before finishing.",
      ["A valid code completes enrollment", "Backup options are offered", "Failed attempts explain why"],
      "Which authenticator apps do users have?", "Authenticator apps in use"),
    F("junior-role-too-broad", "feature_request", "backend", ["frontend"], ("high", "urgent"),
      ["Junior accounts on the {component} can open payroll and billing areas meant for managers.",
       "The newest role we give trainees includes far more of {things} than they need.",
       "Permissions are all-or-nothing and it worries us every audit."],
      "Junior roles can open manager-only areas.",
      "Add a restricted junior role",
      "Add a junior role for the {component} limited to everyday {things} tasks, hide manager areas entirely, and log role changes.",
      ["Junior role hides manager areas", "Blocked areas return no data", "Role changes are logged"],
      "What should juniors still be able to do?", "Junior task list"),
    F("template-library-missing", "feature_request", "frontend", ["content"], ("low", "medium"),
      ["Every new entry for {things} starts from a blank page even though most follow a pattern.",
       "{user} rebuild the same layout for {things} from scratch each week.",
       "Can we save a starting template on the {component}?"],
      "Recurring entries start from blank every time.",
      "Add starting templates",
      "Let {user} save and pick starting templates for {things} on the {component}, with placeholders clearly marked for editing.",
      ["Templates can be saved and picked", "Placeholders are marked", "Templates can be shared with the team"],
      "Which patterns repeat most?", "Common entry patterns"),
    F("expiring-documents-centre", "content_update", "content", ["backend"], ("medium", "high"),
      ["Renewal letters for {things} are not in the document centre, {user} ring us for copies.",
       "Important yearly documents never appear on the {component} for {user} to download.",
       "People expect their statements in the portal and they are simply absent."],
      "Expected documents are missing from the document centre.",
      "Publish yearly documents to the centre",
      "Publish renewal letters and yearly statements for {things} to the document centre on the {component} and notify {user} when they land.",
      ["Documents appear in the centre", "Users are notified on publication", "Older years stay available"],
      "Which documents are expected first?", "Priority documents"),
    F("waitlist-window-too-short", "ux_improvement", "backend", ["frontend"], ("medium", "high"),
      ["A freed slot for {things} is offered to the waitlist for ten minutes, then gone before people see it.",
       "{user} miss waitlist offers because the window closes during work hours.",
       "The hold time on the {component} is far too short for working people."],
      "Waitlist offers expire before people can respond.",
      "Extend waitlist offer windows",
      "Hold freed slots for {things} for a configurable window on the {component}, remind once before expiry, and pass to the next person after.",
      ["Offer windows are configurable", "One reminder is sent", "Expired offers move to the next person"],
      "How long should offers be held?", "Offer hold duration"),
    F("qr-checkin-bright-light", "bug_report", "bug_fix", ["frontend"], ("medium", "high"),
      ["Scanning codes at the {component} fails outdoors, the screen washes out in sunlight.",
       "Check-in codes for {things} will not scan at sunny entrances.",
       "{user} queue up while staff type codes by hand."],
      "Check-in codes fail to scan in bright light.",
      "Make check-in codes sunlight readable",
      "Raise code contrast and size on the {component}, add a manual entry fallback, and test scanning in bright conditions.",
      ["Codes scan in bright light tests", "Manual entry is available", "Code size adapts to screen"],
      "Is it phones or printed codes that fail?", "Failing code format"),
    F("form-field-no-explanation", "content_update", "content", ["frontend"], ("low", "medium"),
      ["Half the fields on the {component} form have no explanation and {user} guess or ring us.",
       "Technical fields for {things} assume knowledge new {user} do not have.",
       "A short hint under each field would end most of these calls."],
      "Form fields lack explanations.",
      "Add field explanations",
      "Add a short plain hint and one example under each technical field for {things} on the {component}, written with the support team.",
      ["Every technical field has a hint", "Hints include an example", "Support calls about fields drop"],
      "Which fields generate the most calls?", "Most confusing fields"),
    F("save-draft-no-timestamp", "ux_improvement", "frontend", ["backend"], ("low", "medium"),
      ["Drafts of {things} on the {component} never say when they were last saved, so {user} cannot tell if it is safe.",
       "People keep pressing save because nothing confirms the draft time.",
       "There is no saved-at indicator anywhere on the {component}."],
      "Drafts give no saved-at confirmation.",
      "Show draft saved times",
      "Show a saved-at time that updates on every save of {things} on the {component}, and warn clearly when a save fails.",
      ["Saved time updates per save", "Failed saves warn clearly", "Time uses the local zone"],
      "How often should drafts auto-save?", "Auto-save interval"),

    F("dashboard-density-toggle", "design_change", "ui_change", ["frontend"], ("low", "medium"),
      ["Power users want denser lists on the {component} while new {user} find them overwhelming.",
       "Can we offer a comfortable and compact view for {things}?",
       "One density for the {component} does not suit everyone who uses it."],
      "List density suits only one kind of user.",
      "Add a density toggle for lists",
      "Add comfortable and compact density options for lists of {things} on the {component} and remember the choice per user.",
      ["Both densities are available", "Choice is remembered", "Row actions stay reachable in compact view"],
      "Which density should be the default?", "Default density"),
    F("illustrations-wrong-setting", "design_change", "ui_change", ["content"], ("low", "medium"),
      ["The illustrations on the {component} show an office tower but our {user} work on sites and depots.",
       "Stock images for {things} look nothing like our customers and they say so.",
       "The pictures on the {component} feel like a different industry entirely."],
      "Imagery does not reflect the users.",
      "Replace imagery with representative images",
      "Replace the stock imagery on the {component} with images that reflect where {user} actually work, checked with two customers first.",
      ["New imagery reflects real settings", "Customers reviewed the choices", "Alt text is updated to match"],
      "Can two customers review the shortlist?", "Customer reviewers"),
    F("named-sender-for-texts", "integration", "backend", ["frontend"], ("medium", "high"),
      ["Text alerts about {things} come from a different random number every time and {user} ignore them.",
       "Can our messages come from one named sender instead of rotating numbers?",
       "People think the alerts are scams because the sender changes weekly."],
      "Text alerts arrive from rotating unknown numbers.",
      "Send texts from a named sender",
      "Register a consistent named sender for text alerts about {things} from the {component} and fall back to one fixed number where names are unsupported.",
      ["Alerts come from one sender identity", "Fallback number is fixed", "Old numbers are retired"],
      "Which sender name should we register?", "Sender name choice"),
    F("analytics-pipeline-feed", "integration", "backend", [], ("medium", "high"),
      ["Our analysts rebuild {things} reports by hand because nothing feeds the reporting warehouse.",
       "Can the {product} push {things} data to our analytics warehouse nightly?",
       "Reporting means exports and spreadsheets every single week."],
      "No automated feed into the analytics warehouse.",
      "Add a nightly analytics feed",
      "Push {things} data from the {product} to the analytics warehouse nightly with a documented schema and failure alerts.",
      ["Nightly pushes complete or alert", "Schema is documented", "Backfill is possible for missed days"],
      "Which warehouse do the analysts use?", "Warehouse platform"),
    F("app-cold-start-slow", "performance", "performance", ["frontend", "backend"], ("medium", "high"),
      ["Opening the {product} first thing takes twenty seconds before {user} can do anything.",
       "Cold starts on the {component} are so slow people reopen it and make it worse.",
       "The first load of the day for {things} crawls, later loads are fine."],
      "First load of the day is very slow.",
      "Speed up cold starts",
      "Profile the first-load path for the {component}, warm the slowest {things} queries, and defer non-essential loading until after the first screen.",
      ["First screen shows within three seconds", "Slowest cold query is fixed", "Non-essential loads are deferred"],
      "Which devices are slowest to start?", "Slowest devices"),
    F("background-sync-battery", "performance", "performance", ["backend"], ("medium", "high"),
      ["The {product} drains phone batteries because it syncs {things} every few minutes all day.",
       "{user} uninstall over battery use, the sync never sleeps.",
       "Background sync for the {component} runs constantly even when nothing changed."],
      "Constant background sync drains batteries.",
      "Make background sync change-aware",
      "Sync {things} in the background only when data changed, batch small updates, and respect the system battery saver.",
      ["No sync runs without changes", "Small updates are batched", "Battery saver is respected"],
      "How fresh must data be for users?", "Freshness tolerance"),
    F("reduce-motion-option", "accessibility", "accessibility", ["frontend", "ui_change"], ("medium", "high"),
      ["Animations on the {component} make some {user} dizzy and there is no way to calm them.",
       "Sliding panels and bouncing alerts for {things} are a problem for motion-sensitive {user}.",
       "The {product} ignores the reduce motion setting from the phone."],
      "Motion effects ignore user preferences.",
      "Honour reduce-motion preferences",
      "Read the system reduce-motion setting in the {product}, replace slides and bounces on the {component} with fades, and add an in-app toggle.",
      ["System reduce-motion is honoured", "An in-app toggle exists", "No essential information is motion-only"],
      "Which animations are essential?", "Essential animations"),
]

# Conflicting requests: two asks that pull against each other. The gold
# output keeps BOTH tasks and asks which instruction takes precedence.
CONFLICTS = [
    ("Require a manager approval for every change to {things}",
     "let staff save changes instantly with no approval step so work never waits",
     "Require approval for every change", "backend",
     "Add a mandatory manager approval step before any change to {things} takes effect.",
     "Let staff save changes instantly with no approval", "frontend",
     "Allow staff to save changes to {things} immediately from the {component} with no approval step."),
    ("Make the {component} form as short as possible with five fields at most",
     "capture every detail we might ever need about {things} on that same form",
     "Shorten the form to five fields", "frontend",
     "Cut the {component} form for {things} to the five most essential fields.",
     "Capture every detail on the form", "content",
     "Add fields to the {component} form covering every detail the team might need about {things}."),
    ("Send {user} a message for every single update to {things}",
     "never message {user} unless something is badly wrong with {things}",
     "Message users on every update", "backend",
     "Send a message to {user} whenever {things} change in any way.",
     "Message users only for serious problems", "backend",
     "Restrict messages about {things} to serious problems only."),
    ("Show the full history of {things} to every team member",
     "hide history from everyone except the person who created the record",
     "Open full history to the whole team", "frontend",
     "Show the complete history of {things} to all team members on the {component}.",
     "Restrict history to the creator", "backend",
     "Limit history of {things} to the record creator only."),
    ("Delete old {things} automatically after 30 days to keep things tidy",
     "keep every record of {things} forever for audit reasons",
     "Auto-delete records after 30 days", "backend",
     "Automatically delete {things} records older than 30 days.",
     "Retain all records indefinitely", "backend",
     "Retain every record of {things} indefinitely for audit."),
    ("Make signing up for the {product} need no account at all",
     "require verified accounts before anyone can touch {things}",
     "Allow use with no account", "frontend",
     "Let people use the {product} for {things} without creating an account.",
     "Require verified accounts first", "backend",
     "Require a verified account before anyone can access {things}."),
    ("Put all {things} on one long page so nothing is hidden",
     "split {things} across short pages so nothing feels overwhelming",
     "Show everything on one long page", "frontend",
     "Present all {things} on a single scrolling page on the {component}.",
     "Split content across short pages", "ui_change",
     "Split {things} across short paged views on the {component}."),
    ("Charge for the {things} export feature as a paid add-on",
     "give the export away free to every account including the smallest",
     "Charge for exports as an add-on", "backend",
     "Gate exports of {things} behind a paid add-on on the {component}.",
     "Make exports free for all accounts", "backend",
     "Provide exports of {things} free to every account tier."),
]

DETAILS = [
    "It has been like this for about three weeks.",
    "It started after the last update.",
    "Our busiest day is when it hurts most.",
    "Three separate people raised it this week.",
    "We noticed it first on a Monday morning.",
    "It happens on phones and on desktop.",
    "Nobody has a workaround right now.",
    "We have a review coming up and this will come up.",
]

VAGUE_TEMPLATES = [
    "Something on the {component} is not right and {user} keep mentioning it, but nobody wrote down exactly what.",
    "The {component} thing is broken again, can someone look at the {things} side of it soon?",
    "It is just not working properly on the {component}, {user} are fed up and I cannot be more specific yet.",
    "There is some kind of problem with {things} on the {component}, it needs sorting but I do not know the details.",
]

REPLIES = {
    "bug_report": "Thanks for flagging that. We will investigate and fix it, then confirm back to you.",
    "ux_improvement": "Thanks, that makes sense. We will make that flow clearer and let you know when it lands.",
    "feature_request": "Thanks for the suggestion. We will scope it properly and share next steps soon.",
    "performance": "Thanks for telling us. We will profile that area and speed it up.",
    "design_change": "Thanks for the honest feedback. We will include that in the next design pass.",
    "content_update": "Thanks for catching that. We will correct the content and check the rest.",
    "integration": "Thanks for the detail. We will scope the connection and share next steps.",
    "accessibility": "Thank you for raising this. We will fix it so everyone can use it.",
}


HOMOPHONES = {
    "queue": "cue", "plain": "plane", "whether": "weather",
    "break": "brake", "wait": "weight", "right": "write",
    "their": "there", "hear": "here", "new": "knew",
}
FILLERS = ["um", "uh", "like", "you know", "so yeah"]


def _fill(template: str, slots: dict) -> str:
    return template.format(**slots)


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def _typo(rng: random.Random, text: str) -> str:
    words = text.split(" ")
    candidates = [i for i, w in enumerate(words)
                  if len(w.strip(".,!?")) >= 6]
    if not candidates:
        return text
    for _ in range(rng.choice([1, 1, 2])):
        i = rng.choice(candidates)
        w = words[i]
        core = w.strip(".,!?")
        if len(core) < 6:
            continue
        pos = rng.randrange(1, len(core) - 1)
        if rng.random() < 0.5:
            core = core[:pos] + core[pos + 1:]
        else:
            core = core[:pos] + core[pos + 1] + core[pos] + core[pos + 2:]
        words[i] = w.replace(w.strip(".,!?"), core)
    return " ".join(words)


def _voice(rng: random.Random, text: str) -> str:
    """Voice-to-text garble: fillers, homophones, run-on sentences."""
    out = text.lower().rstrip(".")
    out = out.replace(". also, ", " and also ").replace(". and ", " and ")
    out = out.replace(", ", " ")
    words = []
    for w in out.split(" "):
        words.append(HOMOPHONES.get(w.strip("."), w))
        if rng.random() < 0.10:
            words.append(rng.choice(FILLERS))
    out = " ".join(words)
    if rng.random() < 0.6:
        out = rng.choice(FILLERS) + " " + out
    return out


def _apply_tone(rng: random.Random, transform: str, feedback: str,
                slots: dict) -> str:
    if transform == "clean":
        return feedback
    if transform == "terse":
        return feedback.split(". ")[0].rstrip(".") + "."
    if transform == "rambling":
        opener = rng.choice([
            "So I was talking to one of the team this morning, and bear with me here, ",
            "Long story, but the short version is this. ",
            "We have mentioned this in meetings a few times now, anyway, ",
        ])
        return opener + feedback[0].lower() + feedback[1:] + \
            " Anyway that is the main thing on our list."
    if transform == "angry":
        return rng.choice([
            "I am really frustrated. ", "This is the third time raising this. ",
            "Honestly this is not good enough. ",
        ]) + feedback
    if transform == "polite":
        return "Hello, I hope you are well. " + feedback + \
            " Thank you so much for looking into it."
    if transform == "formal":
        return "Dear team, I am writing to report the following. " + \
            feedback + " Please advise on the expected timeline."
    if transform == "typo":
        return _typo(rng, feedback)
    if transform == "voice":
        return _voice(rng, feedback)
    return feedback


def _task_from_family(rng, fam, slots, ask: bool, n_criteria: int):
    task_type = fam["type"]
    if fam["alt_types"] and rng.random() < 0.25:
        task_type = rng.choice(fam["alt_types"])
    questions = [_fill(fam["question"], slots)] if ask else []
    return {
        "title": _fill(fam["title"], slots),
        "description": _fill(fam["description"], slots),
        "type": task_type,
        "priority": rng.choice(fam["priorities"]),
        "acceptance_criteria": [_fill(c, slots) for c in
                                rng.sample(fam["criteria"],
                                           min(n_criteria, len(fam["criteria"])))],
        "clarifying_questions": questions,
        "_intent": fam["intent"], "_missing": _fill(fam["missing"], slots),
        "_summary": _fill(fam["summary"], slots), "_key": fam["key"],
    }


def _clean_task(task):
    return {k: task[k] for k in ("title", "description", "type", "priority",
                                 "acceptance_criteria", "clarifying_questions")}


def _make_row(rng, scenario, variant, seen, seed_feedback_norm):
    """Build one row or return None if it cannot be made unique/clean."""
    domain_idx, slots_base, kind = scenario["domain"], scenario["slots"], scenario["kind"]
    domain = DOMAINS[domain_idx]
    slots = dict(slots_base)
    tasks_internal = []
    transform = scenario["transforms"][variant % len(scenario["transforms"])]

    if kind == "conflict":
        c = scenario["conflict"]
        ask_a, ask_b = _fill(c[0], slots), _fill(c[1], slots)
        feedback = f"{ask_a}, but also {ask_b[0].lower() + ask_b[1:]}. We keep going back and forth on this."
        feedback += " " + ["We need one decision we can build to.",
                           "Both views have strong supporters here.",
                           "Please tell us which way to go first."][variant % 3]
        q = "Which of these two instructions should take precedence?"
        for title, ttype, desc in (
                (c[2], c[3], c[4]), (c[5], c[6], c[7])):
            tasks_internal.append({
                "title": _fill(title, slots), "description": _fill(desc, slots),
                "type": ttype, "priority": "high",
                "acceptance_criteria": [
                    "Approach confirmed with the requester first",
                    "Change visible on the " + slots["component"]],
                "clarifying_questions": [q],
                "_intent": "feature_request",
                "_missing": "Which instruction takes precedence",
                "_summary": "Conflicting instructions were given.",
                "_key": scenario["family_key"],
            })
        summary = ("Conflicting requests about " + slots["things"] +
                   ": both asks are kept pending a decision.")
        confidence = round(rng.uniform(0.45, 0.60), 2)
        missing = ["Which instruction takes precedence"]
        intent = "feature_request"
    else:
        fams = scenario["families"]
        clauses = []
        for fam in fams:
            vague = (kind == "vague")
            ask = True if vague else rng.random() < 0.45
            task = _task_from_family(
                rng, fam, slots, ask=ask,
                n_criteria=2 if len(fams) > 1 else rng.choice([2, 2, 3]))
            if vague:
                task["clarifying_questions"] = [
                    _fill(fam["question"], slots),
                    "What exactly should change on the " + slots["component"] + "?"]
                task["_missing"] = _fill(fam["missing"], slots)
            tasks_internal.append(task)
            if vague:
                clauses.append(_fill(VAGUE_TEMPLATES[variant % len(VAGUE_TEMPLATES)], slots))
            else:
                clauses.append(_fill(rng.choice(fam["feedback"]), slots).rstrip("."))
        feedback = clauses[0]
        for clause in clauses[1:]:
            feedback += ". Also, " + clause[0].lower() + clause[1:]
        feedback += "."
        if rng.random() < 0.5:
            feedback += " " + rng.choice(DETAILS)
        if kind == "vague":
            transform = "vague"
            summary = ("Unclear report about " + slots["things"] +
                       " on the " + slots["component"] + "; details are missing.")
            confidence = round(rng.uniform(0.42, 0.58), 2)
        elif len(tasks_internal) == 1:
            summary = tasks_internal[0]["_summary"]
            confidence = round(rng.uniform(0.78, 0.94), 2)
        else:
            labels = [t["_summary"].rstrip(".") for t in tasks_internal]
            summary = "Multiple requests: " + "; ".join(labels) + "."
            confidence = round(rng.uniform(0.72, 0.90), 2)
        if any(t["clarifying_questions"] for t in tasks_internal) and kind != "vague":
            confidence = round(max(0.55, confidence - 0.05), 2)
        missing = []
        for t in tasks_internal:
            if t["clarifying_questions"] and t["_missing"] not in missing:
                missing.append(t["_missing"])
        if kind == "vague" and not missing:
            missing = [tasks_internal[0]["_missing"]]
        missing = missing[:2]
        intent = tasks_internal[0]["_intent"]
        feedback = _apply_tone(rng, transform, feedback, slots)

    if kind == "conflict":
        transform = "conflicting"
    # Uniqueness, blocklist, and length gates.
    if len(feedback) > 320:
        return None
    lowered = feedback.lower() + " " + domain[1].lower()
    if any(re.search(r"\b" + re.escape(w) + r"\b", lowered)
           for w in HELDOUT_BLOCKLIST):
        return None
    key = _normalize(feedback)
    if key in seen or key in seed_feedback_norm:
        return None
    output = {
        "summary": summary,
        "intent": intent,
        "confidence": confidence,
        "tasks": [_clean_task(t) for t in tasks_internal],
        "missing_information": missing,
        "suggested_client_reply": REPLIES[intent],
    }
    if len(json.dumps(output)) > 1080:
        return None
    if kind == "vague":
        assert output["missing_information"]
        assert any(t["clarifying_questions"] for t in output["tasks"])
    row_input = {
        "feedback": feedback,
        "project_context": domain[1] if rng.random() > 0.08 else "",
        "source": f"synthetic_v3_{transform}",
    }
    validate_translate_request(row_input)
    validate_translate_output(output)
    seen.add(key)
    return {"input": row_input, "output": output,
            "_scenario": scenario["scenario_key"],
            "_family": scenario["family_key"],
            "_transform": transform}


def build_scenarios(rng: random.Random) -> list:
    """Scenario instances; each gets exactly one split later."""
    scenarios = []
    tones = ["clean", "terse", "rambling", "angry", "polite", "formal",
             "typo", "voice"]

    def slots_for(domain_idx):
        product, _ctx, users, components, things = DOMAINS[domain_idx]
        return {"user": users, "product": product,
                "component": rng.choice(components),
                "things": rng.choice(things)}

    def add(kind, families, domain_idx, family_key, transforms, variants,
            conflict=None):
        scenarios.append({
            "kind": kind, "families": families, "domain": domain_idx,
            "slots": slots_for(domain_idx), "family_key": family_key,
            "scenario_key": f"{family_key}@{DOMAIN_KEYS[domain_idx]}#{len(scenarios):05d}",
            "transforms": transforms, "variants": variants,
            "conflict": conflict,
        })

    # Single-family scenarios: every family x most domains.
    for fam in FAMILIES:
        domain_order = list(range(len(DOMAINS)))
        rng.shuffle(domain_order)
        for domain_idx in domain_order:
            transforms = rng.sample(tones, 4)
            add("single", [fam], domain_idx, fam["key"], transforms, 4)
    # Multi-task scenarios: pairs of families in one domain.
    for _ in range(1400):
        fams = rng.sample(FAMILIES, 2)
        domain_idx = rng.randrange(len(DOMAINS))
        key = "+".join(f["key"] for f in fams)
        add("multi", fams, domain_idx, key, rng.sample(tones, 3), 3)
    # Vague / ambiguous scenarios.
    for _ in range(650):
        fam = rng.choice(FAMILIES)
        domain_idx = rng.randrange(len(DOMAINS))
        add("vague", [fam], domain_idx, fam["key"], ["vague"], 3)
    # Conflicting-request scenarios.
    for c_idx, conflict in enumerate(CONFLICTS):
        for domain_idx in range(len(DOMAINS)):
            add("conflict", [], domain_idx, f"conflict-{c_idx:02d}",
                ["conflicting"], 3, conflict=conflict)
    rng.shuffle(scenarios)
    return scenarios


def generate(seed_feedback: set, seed: int = 20261218,
             scenario_limit: int | None = None) -> dict:
    """Return {'train': rows, 'heldout': rows, 'dev': rows}.

    Rows carry no split/id yet in _scenario form internally; final rows
    returned here DO have id and split set. Dev rows have split='dev'
    and must be written to the separate dev file (see module docstring).
    """
    rng = random.Random(seed)
    seed_feedback_norm = {_normalize(t) for t in seed_feedback}
    seen = set(seed_feedback_norm)
    scenarios = build_scenarios(rng)
    if scenario_limit:
        scenarios = scenarios[:scenario_limit]
    # Scenario-level split assignment: ~79.5% train, ~11% heldout,
    # ~9.5% dev by scenario, stratified so every kind lands in each.
    by_kind = {}
    for s in scenarios:
        by_kind.setdefault(s["kind"], []).append(s)
    assignment = {}
    for kind, group in by_kind.items():
        rng.shuffle(group)
        n = len(group)
        n_dev = max(1, round(n * 0.095))
        n_held = max(1, round(n * 0.11))
        for i, s in enumerate(group):
            assignment[s["scenario_key"]] = (
                "dev" if i < n_dev else
                "heldout" if i < n_dev + n_held else "train")
    out = {"train": [], "heldout": [], "dev": []}
    counters = Counter()
    for scenario in scenarios:
        split = assignment[scenario["scenario_key"]]
        for variant in range(scenario["variants"]):
            row = None
            for _attempt in range(6):
                row = _make_row(rng, scenario, variant, seen,
                                seed_feedback_norm)
                if row is not None:
                    break
            if row is None:
                continue
            counters[split] += 1
            row["id"] = (f"v3-{split}-{scenario['scenario_key']}"
                         f"-r{variant}")
            row["split"] = split
            final = {"id": row["id"], "split": split,
                     "input": row["input"], "output": row["output"],
                     "_scenario": row["_scenario"],
                     "_family": row["_family"],
                     "_transform": row["_transform"]}
            out[split].append(final)
    return out


def strip_internal(rows: list) -> list:
    return [{"id": r["id"], "split": r["split"], "input": r["input"],
             "output": r["output"]} for r in rows]


def composition(main_rows: list, dev_rows: list, seed_feedback: set,
                all_rows_internal: list) -> dict:
    all_rows = main_rows + dev_rows
    scenario_split = {}
    overlap = 0
    for r in all_rows_internal:
        key = r["_scenario"]
        if key in scenario_split and scenario_split[key] != r["split"]:
            overlap += 1
        scenario_split[key] = r["split"]
    if seed_feedback and isinstance(next(iter(seed_feedback)), dict):
        seed_exact = {r["input"]["feedback"] for r in seed_feedback}
    else:
        seed_exact = set(seed_feedback)
    seed_norm = {_normalize(t) for t in seed_exact}
    corpus_fb = [r["input"]["feedback"] for r in all_rows]
    return {
        "label": "Synthetic template data (tranche 3), not real client feedback",
        "generator": "scripts/generate_corpus_v3.py",
        "total_rows_all_files": len(all_rows),
        "main_file_rows": len(main_rows),
        "dev_file_rows": len(dev_rows),
        "split_main_file": dict(Counter(r["split"] for r in main_rows)),
        "split_all": dict(Counter(r["split"] for r in all_rows)),
        "intent": dict(Counter(r["output"]["intent"] for r in all_rows)),
        "task_type": dict(Counter(t["type"] for r in all_rows
                                  for t in r["output"]["tasks"])),
        "scenario_family_primary": dict(Counter(
            r["_family"].split("+")[0] for r in all_rows_internal)),
        "scenario_families_distinct": len({r["_family"] for r in all_rows_internal}),
        "scenarios_distinct": len(scenario_split),
        "transform": dict(Counter(r["_transform"] for r in all_rows_internal)),
        "source": dict(Counter(r["input"]["source"] for r in all_rows)),
        "tasks_per_example": dict(Counter(
            str(len(r["output"]["tasks"])) for r in all_rows)),
        "multi_task_rows": sum(1 for r in all_rows
                               if len(r["output"]["tasks"]) >= 2),
        "multi_task_share": round(
            sum(1 for r in all_rows if len(r["output"]["tasks"]) >= 2)
            / max(1, len(all_rows)), 4),
        "ambiguous_rows": sum(1 for r in all_rows_internal
                              if r["_transform"] == "vague"),
        "ambiguous_share": round(
            sum(1 for r in all_rows_internal if r["_transform"] == "vague")
            / max(1, len(all_rows)), 4),
        "conflicting_rows": sum(1 for r in all_rows_internal
                                if r["_transform"] == "conflicting"),
        "with_clarifying_questions": sum(
            1 for r in all_rows
            if any(t["clarifying_questions"] for t in r["output"]["tasks"])),
        "with_missing_information": sum(
            1 for r in all_rows if r["output"]["missing_information"]),
        "feedback_chars_max": max(len(r["input"]["feedback"]) for r in all_rows),
        "output_json_chars_max": max(len(json.dumps(r["output"])) for r in all_rows),
        "seed_feedback_overlap_exact": len(set(corpus_fb) & seed_exact),
        "seed_feedback_overlap_normalized": len(
            {_normalize(t) for t in corpus_fb} & seed_norm),
        "scenario_key_overlap_between_splits": overlap,
        "unique_feedback": len({r["input"]["feedback"] for r in all_rows}),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", default="data/corpus_v3.jsonl")
    parser.add_argument("--dev-out", default="data/corpus_v3_dev.jsonl")
    parser.add_argument("--stats-out",
                        default="artifacts/tranche3/dataset_stats.json")
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--seed", type=int, default=20261218)
    parser.add_argument("--tokenizer",
                        default="artifacts/tranche2/tokenizer.json")
    args = parser.parse_args()

    seed_rows = [json.loads(line) for line in
                 Path(args.seed_data).read_text(encoding="utf-8").splitlines()
                 if line.strip()]
    seed_feedback = {r["input"]["feedback"] for r in seed_rows}
    grouped = generate(seed_feedback, seed=args.seed)
    internal = grouped["train"] + grouped["heldout"] + grouped["dev"]
    main_rows = strip_internal(grouped["train"] + grouped["heldout"])
    dev_rows = strip_internal(grouped["dev"])
    # Shuffle main rows deterministically so splits interleave in file.
    rng = random.Random(args.seed + 1)
    rng.shuffle(main_rows)
    rng.shuffle(dev_rows)

    # Proof checks before writing anything.
    all_norm = [_normalize(r["input"]["feedback"]) for r in main_rows + dev_rows]
    assert len(all_norm) == len(set(all_norm)), "duplicate normalized feedback"
    seed_norm = {_normalize(t) for t in seed_feedback}
    assert not (set(all_norm) & seed_norm), "feedback overlaps seed"
    for row in main_rows:
        validate_translate_request(row["input"])
        validate_translate_output(row["output"])
        assert row["split"] in ("train", "heldout")

    stats = composition(main_rows, dev_rows, seed_rows, internal)
    stats["generator_seed"] = args.seed
    stats["seed_rows_deduped_against"] = len(seed_rows)
    # Token-length check with the tranche 2 tokenizer when available.
    tok_path = Path(args.tokenizer)
    if tok_path.exists():
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from freedback_llm.data import encode_example
        from freedback_llm.tokenizer import ByteBPETokenizer
        tok = ByteBPETokenizer.load(tok_path)
        max_len = 0
        for row in (main_rows + dev_rows)[::7]:  # sample every 7th row
            enc = encode_example(tok, row, 10 ** 9)
            max_len = max(max_len, len(enc["input_ids"]))
        stats["token_length_sample_every_7th_max"] = max_len
        stats["token_length_sample_within_512"] = bool(max_len < 512)

    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as fh:
        for row in main_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(args.dev_out, "w", encoding="utf-8") as fh:
        for row in dev_rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    stats_path = Path(args.stats_out)
    stats_path.parent.mkdir(parents=True, exist_ok=True)
    stats_path.write_text(json.dumps(stats, indent=2, sort_keys=True) + "\n",
                          encoding="utf-8")
    print(json.dumps({k: stats[k] for k in (
        "total_rows_all_files", "split_all", "multi_task_share",
        "ambiguous_share", "feedback_chars_max", "output_json_chars_max")},
        indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
