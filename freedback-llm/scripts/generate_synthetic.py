#!/usr/bin/env python3
"""Programmatic combinatorial synthetic dataset for Freedback tranche 2.

Every row is synthetic template data. The input source field says so
(synthetic_email, synthetic_support_ticket, and so on) because the row
schema allows exactly id/split/input/output and source is the honest
label slot. Synthetic rows teach output format and cue-to-intent/task
mapping. They are not real client feedback and must never be reported
as evidence of real-world generalization.

Guarantees enforced here:
- feedback strings are unique within the synthetic set and against all
  seed rows passed with --seed-data (train and held out alike)
- no held-out seed scenario vocabulary appears (blocklist below)
- every output validates against freedback_llm.schema
- intents, task types, and priorities stay inside the dataset_schema
  vocabulary
- 1 to 3 tasks per example, so multi-task structure is common
- deterministic for a fixed --seed

Example:
    PYTHONPATH=src python3 scripts/generate_synthetic.py \
        --count 4000 --heldout 400 --out data/synthetic_v2.jsonl \
        --stats-out artifacts/tranche2/dataset_stats.json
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
PRIORITY_RANK = {name: i for i, name in enumerate(PRIORITIES)}

# Vocabulary from the 12 held-out seed scenarios. Synthetic data must not
# copy or paraphrase those scenarios, so these words never appear.
HELDOUT_BLOCKLIST = (
    "dental", "bakery", "redline", "music lesson", "single sign-on",
    "sso", "itinerary", "oat milk", "punch list", "groomer",
    "unsubscribe", "freezer", "step-free", "museum", "wheelchair",
    "grocery", "cold storage",
)

# (product, context, users, components, things)
DOMAINS = [
    ("invoicing app", "Invoicing app for freelancers with clients, invoices, and payment links.", "freelancers", ["invoice list", "client page", "payment page", "dashboard", "settings page"], ["invoices", "clients", "payments"]),
    ("bike repair system", "Repair tracking system for a bike shop with a service queue and parts inventory.", "shop staff", ["repair queue", "customer list", "parts inventory", "checkout screen", "service calendar"], ["repairs", "parts", "customers"]),
    ("real estate CRM", "CRM for real estate agents tracking leads, properties, and follow ups.", "agents", ["lead list", "property page", "pipeline board", "contact page", "reports page"], ["leads", "properties", "contacts"]),
    ("helpdesk tool", "Helpdesk tool for a small support team handling email tickets.", "support agents", ["ticket queue", "ticket page", "macro list", "customer profile", "reports page"], ["tickets", "replies", "customers"]),
    ("online course platform", "Course platform with video lessons, quizzes, and progress tracking.", "students", ["course page", "lesson player", "quiz page", "progress page", "discussion board"], ["courses", "lessons", "quizzes"]),
    ("warehouse picking app", "Picking app for warehouse staff working from order lists on handheld scanners.", "warehouse staff", ["pick list", "order page", "inventory page", "packing screen", "dashboard"], ["orders", "items", "shipments"]),
    ("restaurant ordering system", "Ordering system for a restaurant with table service and a kitchen display.", "servers", ["menu page", "table view", "order screen", "kitchen display", "checkout screen"], ["orders", "menu items", "tables"]),
    ("fitness tracking app", "Fitness app with workout logs, class schedules, and progress charts.", "members", ["workout log", "class schedule", "profile page", "progress chart", "settings page"], ["workouts", "classes", "goals"]),
    ("expense reporting tool", "Expense tool where employees submit receipts and managers approve them.", "employees", ["expense list", "receipt upload page", "approval queue", "reports page", "settings page"], ["expenses", "receipts", "reports"]),
    ("project board", "Project board for small teams with tasks, timelines, and a backlog.", "team leads", ["board view", "task page", "timeline view", "backlog list", "dashboard"], ["tasks", "projects", "deadlines"]),
    ("podcast hosting platform", "Podcast hosting with episode uploads and download analytics.", "podcasters", ["episode list", "upload page", "analytics page", "show settings", "listener page"], ["episodes", "shows", "downloads"]),
    ("photography portfolio site", "Portfolio site for a photographer with galleries and inquiry forms.", "photographers", ["gallery page", "inquiry form", "pricing page", "client gallery", "contact page"], ["galleries", "photos", "inquiries"]),
    ("car rental dashboard", "Dashboard for a car rental office tracking fleet and reservations.", "rental staff", ["fleet list", "reservation page", "checkout screen", "maintenance log", "reports page"], ["cars", "reservations", "rentals"]),
    ("hotel housekeeping app", "Housekeeping app for hotel staff tracking room status and shifts.", "housekeepers", ["room list", "task board", "shift schedule", "supply page", "dashboard"], ["rooms", "tasks", "shifts"]),
    ("pharmacy refill app", "Refill app where customers request prescription refills and pickup.", "customers", ["refill page", "prescription list", "pickup page", "profile page", "settings page"], ["refills", "prescriptions", "pickups"]),
    ("library catalog", "Public library catalog with search, holds, and account pages.", "patrons", ["search page", "book page", "holds list", "account page", "events page"], ["books", "holds", "due dates"]),
    ("parking permit portal", "City parking permit portal with applications and payments.", "residents", ["permit list", "application form", "payment page", "vehicle page", "dashboard"], ["permits", "vehicles", "payments"]),
    ("nonprofit donor portal", "Donor portal for a nonprofit with campaigns and receipts.", "donors", ["donation page", "donor list", "campaign page", "receipts page", "dashboard"], ["donations", "donors", "campaigns"]),
    ("plumbing dispatch board", "Dispatch board for a plumbing company assigning jobs to technicians.", "dispatchers", ["job board", "technician list", "customer page", "schedule view", "invoice page"], ["jobs", "technicians", "customers"]),
    ("HVAC service tracker", "Service tracker for an HVAC company with equipment and visit reports.", "technicians", ["service list", "equipment page", "visit report", "schedule view", "customer page"], ["visits", "equipment", "customers"]),
    ("fashion storefront", "Online fashion store with product pages, cart, and checkout.", "shoppers", ["product page", "cart page", "checkout page", "size guide", "account page"], ["products", "orders", "sizes"]),
    ("electronics repair tracker", "Repair tracker where customers follow device repair status and quotes.", "customers", ["repair status page", "intake form", "quote page", "pickup page", "dashboard"], ["repairs", "devices", "quotes"]),
    ("farm equipment rental site", "Rental site for farm equipment with availability calendars.", "farmers", ["equipment list", "rental page", "availability calendar", "checkout page", "account page"], ["machines", "rentals", "bookings"]),
    ("marina management tool", "Marina tool tracking slips, boats, and billing.", "boat owners", ["slip map", "billing page", "waitlist page", "profile page", "dashboard"], ["slips", "boats", "invoices"]),
    ("coworking space app", "Coworking app with room reservations, billing, and a community board.", "members", ["room list", "reservation page", "billing page", "community board", "profile page"], ["rooms", "reservations", "invoices"]),
    ("conference event app", "Conference app with agenda, speakers, and attendee profiles.", "attendees", ["agenda page", "speaker list", "session page", "networking page", "profile page"], ["sessions", "speakers", "attendees"]),
    ("survey tool", "Survey tool with a builder, sharing links, and results charts.", "researchers", ["survey builder", "responses page", "sharing page", "results chart", "settings page"], ["surveys", "responses", "questions"]),
    ("student notes app", "Notes app for students with folders, tags, and sharing.", "students", ["notes list", "editor page", "folders page", "sharing page", "search page"], ["notes", "folders", "tags"]),
    ("team password manager", "Password manager for small teams with shared vaults and an audit log.", "team members", ["vault list", "item page", "sharing page", "audit log", "settings page"], ["passwords", "vaults", "members"]),
    ("API monitoring dashboard", "Monitoring dashboard tracking endpoint uptime and incidents.", "developers", ["endpoint list", "alerts page", "uptime chart", "incident page", "settings page"], ["endpoints", "alerts", "incidents"]),
    ("shipping label tool", "Shipping tool for printing labels and comparing carrier rates.", "warehouse staff", ["shipment list", "label page", "address book", "rates page", "dashboard"], ["shipments", "labels", "addresses"]),
    ("clothing returns portal", "Returns portal for a clothing brand with labels and refund status.", "shoppers", ["returns page", "order page", "label page", "refund status page", "help page"], ["returns", "orders", "refunds"]),
    ("language learning app", "Language app with short lessons, practice screens, and streaks.", "learners", ["lesson page", "practice screen", "progress page", "vocabulary list", "profile page"], ["lessons", "words", "streaks"]),
    ("recipe box app", "Recipe app with collections and a shopping list builder.", "home cooks", ["recipe list", "recipe page", "shopping list", "collections page", "search page"], ["recipes", "ingredients", "collections"]),
    ("sports league site", "League site with standings, schedules, and team pages.", "coaches", ["standings page", "schedule page", "team page", "scores page", "registration form"], ["teams", "games", "scores"]),
    ("plant care app", "Plant care app with care schedules and photo logs.", "plant owners", ["plant list", "care schedule", "plant page", "care log", "profile page"], ["plants", "care tasks", "photos"]),
    ("couples budgeting app", "Budgeting app for couples tracking transactions, bills, and goals.", "partners", ["budget page", "transactions list", "goals page", "bills page", "dashboard"], ["transactions", "budgets", "bills"]),
    ("agency time tracker", "Time tracker for an agency with timesheets and approvals.", "consultants", ["timesheet page", "project list", "reports page", "approvals page", "settings page"], ["hours", "projects", "invoices"]),
    ("habit tracker", "Habit tracker with streaks and daily check ins.", "users", ["habits list", "streak chart", "check in screen", "settings page", "profile page"], ["habits", "streaks", "goals"]),
    ("document signing tool", "Signing tool with templates, signing pages, and an audit trail.", "clients", ["document list", "signing page", "templates page", "audit trail", "settings page"], ["documents", "signatures", "templates"]),
    ("childcare attendance app", "Attendance app for a childcare center with billing and messages.", "parents", ["attendance page", "child profile", "billing page", "messages page", "dashboard"], ["children", "attendance records", "invoices"]),
    ("renovation quote tool", "Quote tool for home renovation projects with materials lists.", "homeowners", ["quote page", "project list", "materials list", "contractor page", "dashboard"], ["quotes", "projects", "materials"]),
]

CONTEXT_EXTRAS = [
    "Used daily by {user}.",
    "Small team with no dedicated IT staff.",
    "Most traffic is on phones.",
    "Launched last year and still growing.",
    "Mostly desktop use during work hours.",
    "The owner reviews feedback every week.",
    "",
    "",
]


def A(intent, task_type, alt_types, priorities, label, feedback, summary,
      title, description, criteria, question, missing):
    return {
        "intent": intent, "type": task_type, "alt_types": alt_types,
        "priorities": priorities, "label": label, "feedback": feedback,
        "summary": summary, "title": title, "description": description,
        "criteria": criteria, "question": question, "missing": missing,
    }


# Slots: {user} plural users, {component} a screen, {product}, {things} plural.
ARCHETYPES = [
    # bug_report
    A("bug_report", "bug_fix", ["frontend"], ("high", "urgent"), "a button that does nothing",
      ["The main button on the {component} does nothing when {user} tap it.",
       "Clicking save on the {component} just sits there, nothing happens for {user}.",
       "The button on the {component} stopped working and {user} are stuck."],
      "The main action on the {component} does not respond.",
      "Fix the unresponsive action on the {component}",
      "Find why the main button on the {component} ignores taps, fix the handler, and add a visible pressed state so {user} know it registered.",
      ["The button responds on the first tap", "A loading or pressed state shows immediately", "The action completes without a page refresh"],
      "Does it fail on every device or only some?", "Device and browser where it fails"),
    A("bug_report", "bug_fix", ["frontend"], ("high", "urgent"), "a form that loses entered data",
      ["{user} fill in the {component} form, hit an error, and everything they typed is gone.",
       "If the {component} form fails validation it wipes all the fields and {user} start over.",
       "People keep losing their entries on the {component} whenever something is wrong."],
      "Form errors wipe entered data on the {component}.",
      "Preserve form entries after validation errors",
      "Keep all entered values on the {component} when validation fails, highlight only the wrong fields, and move focus to the first error.",
      ["Entered values survive a validation error", "Only invalid fields are highlighted", "Focus moves to the first error"],
      "Which fields get wiped most often?", "Example of a failing submission"),
    A("bug_report", "bug_fix", ["backend"], ("high", "urgent"), "wrong numbers on screen",
      ["The totals on the {component} do not match the {things} underneath them.",
       "{user} say the numbers on the {component} are just wrong some days.",
       "The count on the {component} says one thing and the list of {things} says another."],
      "Totals on the {component} disagree with the underlying {things}.",
      "Fix incorrect totals on the {component}",
      "Trace how the {component} totals are calculated from {things}, fix the mismatch, and add a check that flags future drift.",
      ["Totals match the underlying {things}", "A regression test covers the bad case", "Drift is flagged in logs"],
      "Can you share one example that is wrong today?", "One wrong total with its source data"),
    A("bug_report", "bug_fix", ["backend"], ("medium", "high"), "duplicate records",
      ["{user} keep creating duplicate {things} because double clicking makes two copies.",
       "We are seeing double {things} in the system and nobody knows which one is real.",
       "Submitting twice on the {component} creates two identical {things}."],
      "Double submits create duplicate {things}.",
      "Prevent duplicate {things} from double submits",
      "Disable the submit action after the first click on the {component} and add a server side guard so one request cannot create two {things}.",
      ["Double clicking creates one record", "The server rejects exact duplicates", "Existing duplicates can be merged or removed"],
      "Should exact duplicates be blocked or merged?", "How existing duplicates should be handled"),
    A("bug_report", "bug_fix", ["frontend", "backend"], ("high", "urgent"), "an error after saving",
      ["Saving on the {component} shows a scary error even though it worked.",
       "{user} get an error message after saving {things} and think it failed.",
       "Every save on the {component} ends with an error popup."],
      "Saving on the {component} shows an error even on success.",
      "Fix the false error after saving",
      "Find why a successful save on the {component} triggers an error message, show a clear success state instead, and log real failures separately.",
      ["Successful saves show success, not an error", "Real failures still show a clear error", "No duplicate retries from confused users"],
      "Does the data actually save when the error shows?", "Whether saved data is complete"),
    A("bug_report", "bug_fix", ["backend"], ("medium", "high"), "filters returning wrong results",
      ["The filter on the {component} shows {things} that should not be there.",
       "Filtering {things} gives wrong results, {user} do not trust it anymore.",
       "When {user} filter by status on the {component} the wrong {things} appear."],
      "Filters on the {component} return wrong {things}.",
      "Fix filtering on the {component}",
      "Reproduce the wrong filter results for {things}, fix the query logic, and add tests for each filter combination {user} rely on.",
      ["Each filter returns only matching {things}", "Combined filters behave as labeled", "Tests cover the reported combination"],
      "Which filter combination goes wrong?", "The exact filter settings used"),
    A("bug_report", "bug_fix", ["backend"], ("medium", "high"), "dates off by one day",
      ["Dates for {things} show one day early for {user} in some time zones.",
       "The {component} shows yesterday for things that happened today.",
       "{user} in other time zones see the wrong day on the {component}."],
      "Dates on the {component} are off by one day in some time zones.",
      "Fix date display across time zones",
      "Store timestamps consistently and render dates for {things} in the viewer time zone on the {component}, then verify around midnight boundaries.",
      ["Dates match local time in tested zones", "Midnight boundary cases pass", "Stored timestamps stay unchanged"],
      "Which time zones are affected?", "Affected time zones"),
    A("bug_report", "bug_fix", ["frontend"], ("medium", "high", "urgent"), "uploads failing silently",
      ["Uploads on the {component} fail with no message and {user} think it worked.",
       "Files just disappear on the {component}, no error, nothing saved.",
       "{user} upload to the {component} and the file never shows up."],
      "Uploads on the {component} fail without any message.",
      "Surface upload failures on the {component}",
      "Show progress and a clear error when an upload on the {component} fails, keep the file ready to retry, and log the failure reason.",
      ["Failed uploads show a clear error", "Retry works without reselecting the file", "Successful uploads confirm visibly"],
      "What file types and sizes fail?", "Failing file type and size"),
    # ux_improvement
    A("ux_improvement", "frontend", ["ui_change"], ("medium", "high"), "an action that is hard to find",
      ["{user} cannot find how to add new {things}, it is buried somewhere.",
       "Nobody finds the main action on the {component} without asking us.",
       "The add button for {things} is hidden and {user} give up."],
      "The main action for {things} is hard to find.",
      "Make the primary action obvious on the {component}",
      "Move the primary action for {things} to a consistent visible spot on the {component} with a clear label {user} recognize.",
      ["The action is visible without scrolling", "The label says what it does", "New users find it without help"],
      "Where do users look first today?", "Where users expect the action"),
    A("ux_improvement", "frontend", ["ui_change"], ("medium", "high"), "too many steps",
      ["It takes like six screens to finish on the {component} and {user} quit halfway.",
       "The flow for {things} is way too long, people abandon it.",
       "{user} complain the {component} flow asks the same things twice."],
      "The {component} flow is too long and loses people.",
      "Shorten the {component} flow",
      "Remove repeated questions in the {component} flow, combine steps where safe, and show progress so {user} know how much is left.",
      ["The flow takes fewer steps than today", "No question is asked twice", "Progress is visible throughout"],
      "Which step loses the most people?", "Drop off point in the flow"),
    A("ux_improvement", "ui_change", ["frontend", "content"], ("low", "medium"), "confusing labels",
      ["The labels on the {component} confuse {user}, nobody knows what they mean.",
       "{user} keep clicking the wrong thing on the {component} because the wording is unclear.",
       "Our menu words for {things} make sense to us, not to {user}."],
      "Labels on the {component} confuse {user}.",
      "Rename confusing labels on the {component}",
      "Rewrite the {component} labels in plain words {user} actually use, keep them consistent across screens, and check the top tasks still read clearly.",
      ["Labels use plain everyday words", "Wording is consistent across screens", "Top tasks are understood without help"],
      "Which labels confuse people most?", "The worst labels today"),
    A("ux_improvement", "frontend", ["ui_change"], ("medium", "high"), "no confirmation after acting",
      ["After saving {things} nothing tells {user} it worked, so they do it again.",
       "There is no confirmation on the {component} and {user} keep asking if it went through.",
       "{user} submit on the {component} and then call us to check it saved."],
      "No confirmation after saving {things}.",
      "Add clear confirmation after actions",
      "Show an immediate success message after actions on the {component} and reflect the change in the list of {things} without a refresh.",
      ["Success is confirmed within a second", "The updated state is visible right away", "Users stop repeating the action"],
      "Do users need an email confirmation too?", "Preferred confirmation channel"),
    A("ux_improvement", "frontend", ["ui_change"], ("medium", "high"), "search results that are hard to scan",
      ["Search results for {things} are a wall of text and {user} cannot scan them.",
       "Finding anything in search on the {component} takes forever.",
       "{user} scroll and scroll through {things} because results all look the same."],
      "Search results for {things} are hard to scan.",
      "Make search results scannable",
      "Show the key fields for {things} in each result, highlight matched terms, and sort by relevance with a clear way to change sorting.",
      ["Key fields show in every result", "Matched terms are highlighted", "Sorting can be changed easily"],
      "What fields do users scan for first?", "Fields users scan for"),
    A("ux_improvement", "frontend", ["content", "ui_change"], ("low", "medium"), "an unhelpful empty state",
      ["New {user} land on an empty {component} and have no idea what to do first.",
       "The empty {component} just says nothing here and people leave.",
       "First time {user} see a blank {component} and think it is broken."],
      "The empty {component} gives new users no first step.",
      "Add a helpful empty state to the {component}",
      "Replace the blank {component} with a short explanation and one clear first action to create the first of their {things}.",
      ["Empty state explains what belongs here", "One clear first action is offered", "Sample content is optional, not forced"],
      "What should a new user do first?", "The intended first action"),
    A("ux_improvement", "frontend", ["bug_fix"], ("medium", "high"), "losing your place going back",
      ["Going back from a detail page resets the {component} list and {user} lose their place.",
       "{user} open one of the {things}, go back, and the filters are gone.",
       "The back button dumps {user} at the top of the {component} every time."],
      "Going back resets the {component} list and filters.",
      "Preserve list state when going back",
      "Keep filters, sorting, and scroll position on the {component} when {user} return from a detail page.",
      ["Filters survive a back navigation", "Scroll position is restored", "Sorting stays as the user left it"],
      "Does it happen in the app, the browser, or both?", "Where back navigation breaks"),
    # feature_request
    A("feature_request", "backend", ["frontend"], ("medium", "high"), "exporting to a spreadsheet",
      ["{user} want to export {things} to a spreadsheet for their own reports.",
       "Can we download {things} as a CSV? {user} ask every week.",
       "People copy {things} by hand because there is no export."],
      "Users want to export {things} to a spreadsheet.",
      "Add CSV export for {things}",
      "Add an export action on the {component} that downloads the filtered {things} as a CSV with the columns {user} see on screen.",
      ["Export respects current filters", "Columns match the on screen fields", "Large exports finish without timing out"],
      "Which columns matter most?", "Required export columns"),
    A("feature_request", "frontend", ["backend"], ("medium", "high"), "bulk editing",
      ["{user} have to edit {things} one by one and it eats their afternoon.",
       "Can we select many {things} and change them all at once?",
       "Updating fifty {things} means fifty trips through the {component}."],
      "Editing {things} one by one is too slow.",
      "Add bulk edit for {things}",
      "Let {user} select multiple {things} on the {component} and apply common changes in one action with a summary before saving.",
      ["Multiple items can be selected", "Common fields edit in bulk", "A summary shows before saving"],
      "Which fields need bulk editing first?", "Fields for bulk edit"),
    A("feature_request", "frontend", ["backend"], ("low", "medium", "high"), "saved views",
      ["{user} set the same filters on the {component} every single morning.",
       "Can people save their favorite view of {things}?",
       "Every day starts with rebuilding the same {component} filter."],
      "Users rebuild the same {component} filters daily.",
      "Add saved views for the {component}",
      "Let {user} save named filter and sort combinations for {things} and reopen them in one click from the {component}.",
      ["Views can be saved with a name", "Saved views reopen in one click", "Views can be renamed and deleted"],
      "Should views be personal or shared?", "Personal or shared views"),
    A("feature_request", "frontend", ["backend"], ("low", "medium"), "duplicating an item",
      ["{user} recreate almost identical {things} from scratch every time.",
       "A duplicate button for {things} would save so much typing.",
       "Copying an existing entry on the {component} is not possible and {user} want it."],
      "Users recreate similar {things} from scratch.",
      "Add duplicate action for {things}",
      "Add a duplicate action that copies an existing entry with a clear copy name, leaving dates and status for {user} to confirm before saving.",
      ["Duplicate copies the main fields", "The copy is clearly named", "Nothing saves until the user confirms"],
      "Which fields should not copy over?", "Fields to exclude from copies"),
    A("feature_request", "backend", ["frontend"], ("medium", "high"), "archiving instead of deleting",
      ["{user} delete old {things} because there is no way to archive them.",
       "Can we archive finished {things} instead of deleting them forever?",
       "Old {things} clutter the {component} but nobody dares delete them."],
      "Old {things} clutter the {component} with no archive option.",
      "Add archiving for {things}",
      "Let {user} archive {things} so they leave the active {component} list but stay searchable and restorable.",
      ["Archived items leave the active list", "Archived items stay searchable", "Archived items can be restored"],
      "Who should be allowed to archive?", "Archive permissions"),
    A("feature_request", "frontend", ["ui_change"], ("low", "medium"), "keyboard shortcuts",
      ["Power users ask for keyboard shortcuts on the {component} all the time.",
       "{user} who live in the {product} want to drive it from the keyboard.",
       "Everything on the {component} needs the mouse and it slows {user} down."],
      "Power users want keyboard shortcuts on the {component}.",
      "Add keyboard shortcuts to the {component}",
      "Add shortcuts for the most common {component} actions, show them in tooltips, and provide a shortcut reference panel.",
      ["Common actions have shortcuts", "Tooltips show the shortcuts", "A reference panel lists them all"],
      "Which actions need shortcuts first?", "Priority shortcut actions"),
    A("feature_request", "frontend", ["content"], ("low", "medium", "high"), "a printable view",
      ["{user} print the {component} and it comes out as a mess.",
       "Can we get a clean print view for {things}?",
       "People screenshot {things} because printing looks broken."],
      "Printing {things} produces a messy page.",
      "Add a clean print view for {things}",
      "Create a print stylesheet for the {component} that shows the key fields of {things} cleanly on one or two pages.",
      ["Print output is clean and readable", "Key fields are included", "Navigation and buttons are hidden in print"],
      "What must appear on the printed page?", "Required print fields"),
    # performance
    A("performance", "performance", ["frontend", "backend"], ("high", "urgent"), "a slow loading page",
      ["The {component} takes forever to load and {user} think it is broken.",
       "Loading {things} spins for ages every morning.",
       "{user} wait ten seconds for the {component} to show anything."],
      "The {component} loads too slowly.",
      "Speed up {component} loading",
      "Profile the {component} load path, cut the slowest queries for {things}, and show useful content progressively instead of a blank spinner.",
      ["First content shows within two seconds", "The slowest query is identified and fixed", "Loading state shows progress, not a blank page"],
      "Is it slow all day or at peak times?", "When slowness happens"),
    A("performance", "performance", ["backend"], ("medium", "high"), "slow search",
      ["Searching {things} takes so long {user} type and go make coffee.",
       "Search on the {component} lags behind typing badly.",
       "{user} avoid search because results for {things} crawl in."],
      "Search over {things} is too slow.",
      "Speed up search over {things}",
      "Add indexes for the searched fields of {things}, debounce typing on the {component}, and cap result size with paging.",
      ["Search returns within a second", "Typing stays responsive", "Results page instead of loading everything"],
      "How many records are being searched?", "Record count searched"),
    A("performance", "performance", ["frontend"], ("medium", "high"), "slow charts",
      ["The charts on the {component} freeze the page when they load.",
       "{user} open the {component} and the whole tab hangs on charts.",
       "Dashboard charts for {things} take ages and block everything else."],
      "Charts on the {component} freeze the page.",
      "Make {component} charts load without freezing",
      "Load chart data for {things} after the main {component} content, aggregate on the server, and render charts progressively.",
      ["Main content is usable before charts", "The page never freezes on load", "Chart data is aggregated server side"],
      "Which chart is the slowest?", "Slowest chart"),
    A("performance", "performance", ["backend", "frontend"], ("medium", "high", "urgent"), "slow saving",
      ["Saving {things} takes so long {user} click again and make duplicates.",
       "The save button on the {component} spins forever.",
       "{user} wait and wait after hitting save on the {component}."],
      "Saving on the {component} is slow enough to cause repeat clicks.",
      "Speed up saving and block repeat clicks",
      "Disable save after the first click with a clear saving state, then profile and cut the slowest part of saving {things}.",
      ["Save cannot be clicked twice", "A saving state shows immediately", "Save completes noticeably faster"],
      "How long does saving take today?", "Current save time"),
    A("performance", "performance", ["frontend"], ("medium", "high"), "a list that freezes while scrolling",
      ["Scrolling the list of {things} stutters and freezes on phones.",
       "The {component} list janks badly once there are many {things}.",
       "{user} cannot scroll through {things} smoothly at all."],
      "Scrolling {things} freezes on the {component}.",
      "Fix scrolling performance for long lists",
      "Virtualize the {component} list so only visible {things} render, and trim heavy per row work.",
      ["Scrolling stays smooth with long lists", "Only visible rows render", "Row actions still work while scrolling"],
      "How long are the lists that freeze?", "List length that freezes"),
    A("performance", "performance", ["backend"], ("medium", "high"), "slow report generation",
      ["Generating reports on {things} times out half the time.",
       "{user} run a report on the {component} and it just dies.",
       "Monthly reports for {things} take so long people give up."],
      "Reports on {things} time out.",
      "Make report generation reliable",
      "Generate {things} reports in the background, notify {user} when ready, and cache repeated report runs.",
      ["Reports finish without timing out", "Users are notified when ready", "Repeated runs reuse cached results"],
      "Which report times out most?", "Worst report"),
    A("performance", "performance", ["frontend"], ("low", "medium", "high"), "slow loading images",
      ["Images on the {component} load slowly and the page jumps around.",
       "{user} on slow connections stare at blank boxes on the {component}.",
       "Photos of {things} take forever and shift the layout."],
      "Images on the {component} load slowly and shift layout.",
      "Optimize image loading on the {component}",
      "Serve resized images for {things}, reserve space so layout does not jump, and lazy load images below the fold.",
      ["Images are served at display size", "Layout does not jump while loading", "Below fold images load lazily"],
      "Are the originals very large files?", "Original image sizes"),
    # design_change
    A("design_change", "ui_change", ["frontend"], ("low", "medium"), "colors that clash",
      ["The colors on the {component} clash and {user} say it looks cheap.",
       "Our brand colors fight each other on the {component}.",
       "{user} keep saying the {product} colors look off."],
      "Colors on the {component} clash with the brand.",
      "Fix the color palette on the {component}",
      "Apply a consistent palette to the {component} using the brand colors, check contrast, and remove one off shades.",
      ["Palette matches brand colors", "Text contrast passes basic checks", "No one off shades remain"],
      "Is there a brand palette to follow?", "Brand palette"),
    A("design_change", "ui_change", ["frontend"], ("low", "medium"), "cramped spacing",
      ["Everything on the {component} is cramped together and hard to read.",
       "{user} say the {component} feels squished, especially on phones.",
       "The {things} list is so dense people tap the wrong row."],
      "Spacing on the {component} is too cramped.",
      "Open up spacing on the {component}",
      "Increase padding and row height on the {component}, group related fields, and verify tap targets on small phones.",
      ["Rows are easy to tap accurately", "Related fields are grouped visually", "Small screens stay readable"],
      "Is it worse on phones or desktop?", "Where cramping is worst"),
    A("design_change", "ui_change", ["content", "frontend"], ("low", "medium"), "weak heading hierarchy",
      ["Headings on the {component} all look the same size and {user} get lost.",
       "Nothing stands out on the {component}, it is one flat block.",
       "{user} cannot tell what matters most on the {component}."],
      "Heading hierarchy on the {component} is flat.",
      "Strengthen heading hierarchy on the {component}",
      "Set clear heading sizes and weights on the {component} so the main message and sections scan in order.",
      ["Headings form a clear hierarchy", "The main message stands out first", "Sections scan in a sensible order"],
      "What should stand out first?", "Top message priority"),
    A("design_change", "ui_change", ["frontend"], ("low", "medium", "high"), "inconsistent buttons",
      ["Buttons look different on every screen and {user} are not sure what is clickable.",
       "The {component} buttons do not match the rest of the {product}.",
       "Some buttons on the {component} look like plain text to {user}."],
      "Button styles are inconsistent across screens.",
      "Unify button styles",
      "Define primary and secondary button styles and apply them across the {component} and related screens so clickable things look clickable.",
      ["Primary actions share one style", "Secondary actions are visibly quieter", "Text links no longer look like buttons"],
      "Is there a design system to match?", "Design system reference"),
    A("design_change", "ui_change", ["frontend", "content"], ("low", "medium"), "a dated look",
      ["The {component} looks dated next to competitors and {user} notice.",
       "{user} say the {product} looks like it is from ten years ago.",
       "The cards for {things} look old fashioned and tired."],
      "The {component} looks dated to {user}.",
      "Refresh the {component} visual design",
      "Modernize the {component} cards, typography, and spacing while keeping the layout {user} already know.",
      ["The design looks current", "Layout stays familiar to users", "Typography is consistent"],
      "Any competitor look you like?", "Design references"),
    A("design_change", "ui_change", ["frontend"], ("low", "medium"), "a cluttered header",
      ["The header on the {component} has too much stuff and {user} ignore it.",
       "Our top bar is cluttered with links nobody clicks.",
       "{user} cannot find the important links in the crowded header."],
      "The header is cluttered and key links get lost.",
      "Simplify the header",
      "Trim the header to the links {user} actually use, group the rest under one menu, and keep the primary action visible.",
      ["Header shows only key links", "Secondary links live in one menu", "Primary action stays visible"],
      "Which header links get clicked?", "Header click data"),
    # content_update
    A("content_update", "content", ["frontend"], ("medium", "high"), "outdated pricing text",
      ["The pricing text on the {component} still shows last year numbers.",
       "{user} quote old prices from the {component} and we have to honor them.",
       "Our prices changed months ago but the {component} never did."],
      "Pricing text on the {component} is outdated.",
      "Update pricing content on the {component}",
      "Replace the pricing copy on the {component} with current numbers, check related pages for the same text, and note the change date.",
      ["Prices match current pricing", "Related pages are consistent", "No old numbers remain searchable"],
      "What are the current prices?", "Current price list"),
    A("content_update", "content", ["frontend"], ("medium", "high", "urgent"), "wrong contact or hours info",
      ["The hours on the {component} are wrong and {user} show up when we are closed.",
       "Our phone number on the {component} is an old one.",
       "{user} keep using the wrong address from the {component}."],
      "Contact or hours info on the {component} is wrong.",
      "Correct contact and hours information",
      "Fix the hours, phone, and address on the {component} and sweep the rest of the {product} for the same outdated details.",
      ["Hours and contact details are correct", "The same details match everywhere", "Old details no longer appear"],
      "What are the correct details?", "Correct hours and contact details"),
    A("content_update", "content", ["ui_change"], ("low", "medium"), "typos in headings",
      ["There are typos in the {component} headings and {user} screenshot them.",
       "Our headings for {things} have spelling mistakes.",
       "{user} pointed out embarrassing typos on the {component}."],
      "Headings on the {component} contain typos.",
      "Fix heading typos and proofread key pages",
      "Correct the typos on the {component} and proofread the main pages for {things} before publishing.",
      ["Known typos are fixed", "Main pages are proofread", "No new typos are introduced"],
      "Which pages were screenshotted?", "Pages with known typos"),
    A("content_update", "content", ["frontend"], ("low", "medium", "high"), "old product names",
      ["The {component} still uses the old name for our {things}.",
       "{user} get confused because names changed but the {component} did not.",
       "Half the {product} says the new name and half says the old one."],
      "Old names for {things} still appear on the {component}.",
      "Update product names everywhere",
      "Replace old names for {things} across the {component} and related pages, then search the {product} for leftovers.",
      ["New names appear consistently", "Search finds no old names", "Links and labels still make sense"],
      "What is the exact new naming?", "Approved new names"),
    A("content_update", "content", ["frontend"], ("low", "medium"), "an outdated FAQ",
      ["The FAQ answers about {things} are from two versions ago.",
       "{user} follow the help page and it describes screens that moved.",
       "Our help content for the {component} no longer matches the product."],
      "Help content for the {component} is outdated.",
      "Refresh help content for the {component}",
      "Rewrite the FAQ and help steps for the {component} to match the current screens, with screenshots where steps changed.",
      ["Help steps match current screens", "Changed steps have fresh screenshots", "Old instructions are removed"],
      "Which answers are most wrong?", "Worst help articles"),
    A("content_update", "content", ["frontend"], ("low", "medium", "high"), "missing how to steps",
      ["There is no guide for common {things} tasks and {user} email us instead.",
       "{user} ask how to do basic things on the {component} every day.",
       "New {user} have no instructions for getting started with {things}."],
      "Basic how to guidance for {things} is missing.",
      "Add getting started guidance for {things}",
      "Write short step guides for the top {things} tasks and link them from the {component} where {user} get stuck.",
      ["Top tasks have short guides", "Guides link from the relevant screens", "Support questions on these tasks drop"],
      "Which tasks generate the most email?", "Most asked tasks"),
    # integration
    A("integration", "backend", ["frontend"], ("medium", "high"), "syncing with an accounting tool",
      ["{user} retype {things} into their accounting tool by hand.",
       "Can the {product} sync {things} with accounting software?",
       "Finance wants {things} pushed to the accounting system automatically."],
      "Users retype {things} into accounting software.",
      "Sync {things} with the accounting tool",
      "Build a sync that pushes {things} to the accounting tool on a schedule, maps fields clearly, and reports sync errors to an admin.",
      ["Records sync without manual entry", "Field mapping is documented", "Sync errors are visible to admins"],
      "Which accounting tool and plan?", "Accounting tool details"),
    A("integration", "backend", ["frontend"], ("medium", "high"), "calendar sync",
      ["{user} want {things} to show up on their own calendars.",
       "Can dates from the {component} sync to personal calendars?",
       "People miss dates because {things} never reach their calendar."],
      "Dates for {things} do not reach user calendars.",
      "Add calendar sync for {things}",
      "Offer a calendar feed for {things} that {user} can subscribe to, updating when dates change on the {component}.",
      ["A subscribe link is available", "Date changes update the feed", "Private details stay out of the feed"],
      "Which calendar apps matter most?", "Target calendar apps"),
    A("integration", "backend", ["frontend"], ("low", "medium", "high"), "chat notifications",
      ["The team wants a chat message when new {things} arrive.",
       "Can the {product} post to our team chat when {things} change?",
       "{user} miss new {things} because nobody watches the {component}."],
      "New {things} go unnoticed without chat alerts.",
      "Post team chat alerts for new {things}",
      "Send a team chat message when important {things} are created or change status, with a link back to the {component}.",
      ["Alerts fire on the agreed events", "Messages link back to the record", "Alert volume stays reasonable"],
      "Which events deserve an alert?", "Alert worthy events"),
    A("integration", "backend", ["frontend"], ("medium", "high"), "webhooks for other tools",
      ["{user} want webhooks so their other tools react to {things}.",
       "Can we get an API event when {things} change status?",
       "Integrators keep asking how to hear about {things} changes."],
      "Integrators need events when {things} change.",
      "Add webhooks for {things} changes",
      "Emit signed webhook events when {things} are created or change status, with retries and a delivery log admins can inspect.",
      ["Events fire on create and status change", "Payloads are signed", "Failed deliveries retry and are logged"],
      "Which events do integrators need first?", "Priority webhook events"),
    A("integration", "backend", ["frontend"], ("medium", "high", "urgent"), "importing from a spreadsheet",
      ["New {user} have {things} in a spreadsheet and no way to import them.",
       "Onboarding means typing hundreds of {things} by hand.",
       "Can people upload a spreadsheet of {things} to get started?"],
      "New users cannot import existing {things}.",
      "Add spreadsheet import for {things}",
      "Let {user} upload a spreadsheet of {things}, preview column mapping, fix errors row by row, and import the clean rows.",
      ["Spreadsheet upload works", "Column mapping can be previewed", "Bad rows are reported, good rows import"],
      "What does a typical spreadsheet look like?", "Sample import file"),
    A("integration", "backend", ["frontend"], ("medium", "high"), "connecting a payment provider",
      ["{user} want to take card payments for {things} inside the {product}.",
       "Can we connect our payment provider so {things} can be paid online?",
       "Payments for {things} happen outside the system and tracking is a mess."],
      "Payments for {things} happen outside the {product}.",
      "Connect the payment provider for {things}",
      "Integrate the payment provider so {user} can pay for {things} in the {product}, with receipts and failed payment handling.",
      ["Card payment works end to end", "Receipts are issued automatically", "Failed payments show a clear retry path"],
      "Which payment provider is approved?", "Payment provider choice"),
    # accessibility
    A("accessibility", "accessibility", ["ui_change", "frontend"], ("medium", "high"), "low contrast text",
      ["The light gray text on the {component} is unreadable for older {user}.",
       "{user} with weak vision cannot read the {component} labels.",
       "Text on the {component} blends into the background."],
      "Low contrast text on the {component} is hard to read.",
      "Raise text contrast on the {component}",
      "Darken body and label text on the {component} to meet contrast guidelines and check muted text everywhere it appears.",
      ["Body text meets contrast guidelines", "Labels are readable in bright light", "Muted text is checked site wide"],
      "Which screens are hardest to read?", "Hardest screens to read"),
    A("accessibility", "accessibility", ["frontend", "ui_change"], ("medium", "high"), "tiny tap targets",
      ["Buttons on the {component} are tiny and {user} tap the wrong one.",
       "Older {user} cannot hit the small controls on the {component}.",
       "The action icons for {things} are too small on phones."],
      "Tap targets on the {component} are too small.",
      "Enlarge tap targets on the {component}",
      "Grow buttons and row actions on the {component} to comfortable tap sizes with spacing so neighboring actions are not hit by mistake.",
      ["Targets meet minimum tap size", "Spacing prevents wrong taps", "Layout still fits small phones"],
      "Which controls get mis-tapped most?", "Most mis-tapped controls"),
    A("accessibility", "accessibility", ["frontend"], ("medium", "high", "urgent"), "missing screen reader labels",
      ["Screen reader users hear button button button on the {component}.",
       "The icon buttons for {things} have no labels for screen readers.",
       "{user} using assistive tech cannot tell what the {component} controls do."],
      "Icon controls on the {component} lack screen reader labels.",
      "Label all controls for screen readers",
      "Add descriptive labels to icon buttons on the {component}, mark decorative images as decorative, and test the main flow with a screen reader.",
      ["Every control announces its purpose", "Decorative images are skipped", "Main flow works with a screen reader"],
      "Which assistive tech do users run?", "Assistive tech in use"),
    A("accessibility", "accessibility", ["frontend", "ui_change"], ("medium", "high"), "invisible keyboard focus",
      ["Keyboard users cannot see where they are on the {component}.",
       "Tabbing through {things} shows no focus outline at all.",
       "{user} who navigate by keyboard get lost on the {component}."],
      "Keyboard focus is invisible on the {component}.",
      "Make keyboard focus visible",
      "Add a clear focus outline to interactive elements on the {component} and verify tab order follows the visual layout.",
      ["Focus is clearly visible while tabbing", "Tab order matches visual order", "No element traps keyboard focus"],
      "Are there other keyboard blockers?", "Known keyboard blockers"),
    A("accessibility", "accessibility", ["frontend", "content"], ("medium", "high"), "errors shown by color only",
      ["Form errors on the {component} are just red borders, colorblind {user} miss them.",
       "{user} cannot tell which fields failed because only the color changes.",
       "The {component} marks errors in red with no text explanation."],
      "Form errors on the {component} rely on color alone.",
      "Explain form errors in text",
      "Add text error messages next to invalid fields on the {component}, summarize errors at the top, and keep color as a secondary cue.",
      ["Each error has a text message", "An error summary appears at the top", "Color is no longer the only cue"],
      "Which forms cause the most trouble?", "Problem forms"),
    A("accessibility", "accessibility", ["content", "frontend"], ("low", "medium", "high"), "missing captions",
      ["Videos on the {component} have no captions and deaf {user} are shut out.",
       "{user} watch training videos on mute and miss everything.",
       "Our help videos for {things} need captions."],
      "Videos on the {component} lack captions.",
      "Add captions to {component} videos",
      "Caption the videos on the {component}, provide transcripts, and make the player controls keyboard reachable.",
      ["Videos have accurate captions", "Transcripts are available", "Player controls work by keyboard"],
      "How many videos need captions?", "Video count"),
    A("accessibility", "accessibility", ["frontend", "ui_change"], ("medium", "high"), "zoom breaking the layout",
      ["Zooming the {component} to read it breaks the layout completely.",
       "{user} who zoom in lose half the {component} off screen.",
       "At larger text sizes the {things} list overlaps itself."],
      "Zooming the {component} breaks the layout.",
      "Make the {component} survive zoom",
      "Fix the {component} layout so it stays usable at 200 percent zoom and large text sizes without horizontal scrolling.",
      ["Layout works at 200 percent zoom", "No horizontal scrolling is needed", "Text does not overlap at large sizes"],
      "What zoom level do users need?", "Required zoom level"),
]

SEVERITY_SUFFIX = {
    "urgent": ["This is blocking people today.", "It is urgent, work is stopped.", "Please treat this as urgent."],
    "high": ["Several {user} complained this week.", "This keeps coming up with {user}.", "It is hurting us with {user} right now."],
    "medium": ["It comes up a few times a month.", "Not an emergency, but it keeps happening.", "Worth fixing soon."],
    "low": ["No rush, just polish when there is time.", "Low priority, whenever it fits.", "Nice to have, not urgent at all."],
}

REPLIES = {
    "bug_report": [
        "Thanks for flagging that. We will dig into the {component} and fix it.",
        "Sorry about that. We are on it and will confirm once the {component} behaves.",
        "Got it, that should not happen. We will fix the {component} and follow up.",
    ],
    "ux_improvement": [
        "Thanks, that makes sense. We will make the {component} easier to use.",
        "Got it. We will simplify that flow and let you know when it lands.",
        "Appreciate the note. We will rework the {component} so it is clearer.",
    ],
    "feature_request": [
        "Thanks for the suggestion. We will look at adding that for {things}.",
        "Good idea. We will scope it and share a timeline soon.",
        "Got it. That is on our list now and we will update you.",
    ],
    "performance": [
        "Thanks for telling us. We will profile the {component} and speed it up.",
        "Sorry for the wait times. We are working on making the {component} faster.",
        "Got it. Performance work on the {component} is queued up.",
    ],
    "design_change": [
        "Thanks for the honest feedback. We will refresh the {component} look.",
        "Got it. A design pass on the {component} is coming.",
        "Appreciate it. We will clean up the {component} visuals.",
    ],
    "content_update": [
        "Thanks for catching that. We will update the {component} content.",
        "Good spot. We will correct that information right away.",
        "Got it. We will refresh that content and double check the rest.",
    ],
    "integration": [
        "Thanks, we hear this a lot. We will scope the connection for {things}.",
        "Got it. We will look into linking that up and share next steps.",
        "Appreciate the detail. Integration work for {things} is on the roadmap.",
    ],
    "accessibility": [
        "Thank you for raising this. We will fix the {component} so everyone can use it.",
        "Got it, and sorry for the barrier. Accessibility fixes for the {component} are queued.",
        "Thanks for telling us. We will make the {component} work with assistive tech.",
    ],
}

SOURCES = [
    ("synthetic_email", 30), ("synthetic_support_ticket", 28),
    ("synthetic_call_notes", 18), ("synthetic_chat", 10),
    ("synthetic_design_review", 7), ("synthetic_survey", 7),
]

TYPO_WORDS_OK = True  # typos only touch long non-cue words, see _typo


def _fill(template: str, slots: dict) -> str:
    return template.format(**slots)


def _typo(rng: random.Random, text: str) -> str:
    """One or two light typos in long words, cue words left readable."""
    words = text.split(" ")
    candidates = [i for i, w in enumerate(words) if len(w.strip(".,!?")) >= 6]
    if not candidates:
        return text
    for _ in range(rng.choice([1, 1, 2])):
        i = rng.choice(candidates)
        w = words[i]
        core = w.strip(".,!?")
        if len(core) < 6:
            continue
        pos = rng.randrange(1, len(core) - 1)
        if rng.random() < 0.5:  # drop a letter
            core = core[:pos] + core[pos + 1:]
        else:  # swap neighbours
            core = core[:pos] + core[pos + 1] + core[pos] + core[pos + 2:]
        words[i] = w.replace(w.strip(".,!?"), core)
    return " ".join(words)


def _normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def generate(count: int, heldout: int, seed: int, seed_feedback: set) -> list:
    rng = random.Random(seed)
    rows = []
    seen = set(seed_feedback)
    attempts = 0
    while len(rows) < count:
        attempts += 1
        if attempts > count * 60:
            raise RuntimeError("could not generate enough unique synthetic rows")
        product, context, users, components, things = rng.choice(DOMAINS)
        slots = {
            "user": users, "product": product,
            "component": rng.choice(components), "things": rng.choice(things),
        }
        n_tasks = rng.choices([1, 2, 3], weights=[42, 36, 22])[0]
        issues = rng.sample(ARCHETYPES, n_tasks)
        # Distinct labels so a multi-issue example never repeats itself.
        if len({i["label"] for i in issues}) != n_tasks:
            continue
        tasks = []
        clauses = []
        for issue in issues:
            priority = rng.choice(issue["priorities"])
            task_type = issue["type"]
            if issue["alt_types"] and rng.random() < 0.25:
                task_type = rng.choice(issue["alt_types"])
            vague = rng.random() < 0.22
            ask = rng.random() < (0.55 if vague or issue["intent"] in
                                  ("feature_request", "design_change", "integration") else 0.26)
            questions = [_fill(issue["question"], slots)] if ask else []
            if ask and n_tasks == 1 and rng.random() < 0.12:
                questions.append("Any deadline we should plan around?")
            n_criteria = rng.choice([2, 2, 3]) if n_tasks == 1 else 2
            criteria = [_fill(c, slots) for c in rng.sample(
                issue["criteria"], n_criteria)]
            tasks.append({
                "title": _fill(issue["title"], slots),
                "description": _fill(issue["description"], slots),
                "type": task_type,
                "priority": priority,
                "acceptance_criteria": criteria,
                "clarifying_questions": questions,
                "_intent": issue["intent"],
                "_label": issue["label"],
                "_missing": _fill(issue["missing"], slots),
                "_summary": _fill(issue["summary"], slots),
            })
            clause = _fill(rng.choice(issue["feedback"]), slots)
            clauses.append(clause.rstrip("."))
        # Usually most severe issue first; primary intent is always the
        # first issue mentioned, which keeps the mapping teachable
        # without starving low severity intents.
        if rng.random() < 0.6:
            order = sorted(range(n_tasks),
                           key=lambda i: -PRIORITY_RANK[tasks[i]["priority"]])
        else:
            order = list(range(n_tasks))
        tasks = [tasks[i] for i in order]
        clauses = [clauses[i] for i in order]
        top_priority = tasks[0]["priority"]

        joiners = [". Also, ", ". And ", ". On top of that, ", "; also "]
        feedback = clauses[0]
        for clause in clauses[1:]:
            joiner = rng.choice(joiners)
            piece = clause[0].lower() + clause[1:] if joiner.endswith(", ") or joiner == "; also " else clause
            feedback += joiner + piece
        feedback += "."

        style = rng.choices(
            ["plain", "reported", "vague", "messy", "question", "short"],
            weights=[38, 14, 14, 16, 8, 10])[0]
        if rng.random() < (0.55 if n_tasks == 1 else 0.40):
            feedback += " " + _fill(rng.choice(SEVERITY_SUFFIX[top_priority]), slots)
        if style == "reported":
            feedback = rng.choice([
                "A customer told us: ", "Feedback from a user: ",
                "Heard on a call today: ", "From the support inbox: ",
            ]) + feedback[0].lower() + feedback[1:]
        elif style == "vague":
            feedback = rng.choice([
                "Not sure how to explain it, but ",
                "Something feels off. ",
                "Hard to describe, but ",
            ]) + feedback[0].lower() + feedback[1:]
        elif style == "messy":
            feedback = _typo(rng, feedback.lower().replace(". also, ", " also ").replace(". and ", " and "))
            feedback = feedback.rstrip(".")
        elif style == "question":
            feedback += " " + rng.choice([
                "Can this be sorted out?", "Is there a fix coming?",
                "What can we do about this?",
            ])
        elif style == "short" and n_tasks == 1:
            feedback = clauses[0] + "."

        if len(feedback) > 400:
            continue
        key = _normalize(feedback)
        if key in seen:
            continue
        lowered = feedback.lower()
        if any(re.search(r"\b" + re.escape(word) + r"\b", lowered)
               for word in HELDOUT_BLOCKLIST):
            continue

        if n_tasks == 1:
            summary = tasks[0]["_summary"]
        else:
            labels = [t["_label"] for t in tasks]
            count_word = "Two" if n_tasks == 2 else "Three"
            summary = count_word + " issues: " + ", ".join(labels[:-1]) + " and " + labels[-1] + "."
            summary = summary[0].upper() + summary[1:]
        missing = []
        for task in tasks:
            if task["clarifying_questions"] and rng.random() < 0.8:
                if task["_missing"] not in missing:
                    missing.append(task["_missing"])
        if not missing and rng.random() < 0.15:
            missing = [tasks[0]["_missing"]]
        missing = missing[:2]

        base = {"plain": 0.88, "reported": 0.85, "vague": 0.68,
                "messy": 0.76, "question": 0.84, "short": 0.80}[style]
        confidence = base - 0.03 * (n_tasks - 1)
        if any(t["clarifying_questions"] for t in tasks):
            confidence -= 0.04
        confidence += rng.uniform(-0.05, 0.05)
        confidence = round(min(0.97, max(0.52, confidence)), 2)

        intent = tasks[0]["_intent"]
        output_tasks = [{k: t[k] for k in (
            "title", "description", "type", "priority",
            "acceptance_criteria", "clarifying_questions")} for t in tasks]
        output = {
            "summary": summary,
            "intent": intent,
            "confidence": confidence,
            "tasks": output_tasks,
            "missing_information": missing,
            "suggested_client_reply": _fill(rng.choice(REPLIES[intent]), slots),
        }
        if len(json.dumps(output)) > 1650:
            continue
        source = rng.choices([s for s, _ in SOURCES],
                             weights=[w for _, w in SOURCES])[0]
        extra = _fill(rng.choice(CONTEXT_EXTRAS), slots) if rng.random() < 0.55 else ""
        project_context = (context + " " + extra).strip() if rng.random() > 0.10 else ""
        row_input = {"feedback": feedback, "project_context": project_context,
                     "source": source}
        # Schema gate: a generated row that fails validation is a bug.
        validate_translate_request(row_input)
        validate_translate_output(output)
        seen.add(key)
        rows.append({"input": row_input, "output": output, "_product": product})

    rng.shuffle(rows)
    for index, row in enumerate(rows):
        row["id"] = f"synth-{index + 1:04d}"
        row["split"] = "heldout" if index >= count - heldout else "train"
    return rows


def composition(rows: list) -> dict:
    return {
        "total": len(rows),
        "split": dict(Counter(r["split"] for r in rows)),
        "intent": dict(Counter(r["output"]["intent"] for r in rows)),
        "task_type": dict(Counter(t["type"] for r in rows for t in r["output"]["tasks"])),
        "priority": dict(Counter(t["priority"] for r in rows for t in r["output"]["tasks"])),
        "tasks_per_example": dict(Counter(len(r["output"]["tasks"]) for r in rows)),
        "source": dict(Counter(r["input"]["source"] for r in rows)),
        "domains": len({r["_product"] for r in rows}),
        "archetypes": len(ARCHETYPES),
        "with_clarifying_questions": sum(
            1 for r in rows if any(t["clarifying_questions"] for t in r["output"]["tasks"])),
        "with_missing_information": sum(
            1 for r in rows if r["output"]["missing_information"]),
        "empty_project_context": sum(1 for r in rows if not r["input"]["project_context"]),
        "confidence_min": min(r["output"]["confidence"] for r in rows),
        "confidence_max": max(r["output"]["confidence"] for r in rows),
        "feedback_chars_max": max(len(r["input"]["feedback"]) for r in rows),
        "output_json_chars_max": max(len(json.dumps(r["output"])) for r in rows),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=4000)
    parser.add_argument("--heldout", type=int, default=400)
    parser.add_argument("--seed", type=int, default=20261217)
    parser.add_argument("--seed-data", default="data/seed_sft.jsonl")
    parser.add_argument("--out", default="data/synthetic_v2.jsonl")
    parser.add_argument("--stats-out", default=None)
    args = parser.parse_args()

    seed_feedback = set()
    for line in Path(args.seed_data).read_text(encoding="utf-8").splitlines():
        if line.strip():
            seed_feedback.add(_normalize(json.loads(line)["input"]["feedback"]))
    rows = generate(args.count, args.heldout, args.seed, seed_feedback)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(
                {"id": row["id"], "split": row["split"],
                 "input": row["input"], "output": row["output"]},
                ensure_ascii=False) + "\n")
    stats = composition(rows)
    stats["seed_rows_deduped_against"] = len(seed_feedback)
    stats["generator_seed"] = args.seed
    stats["label"] = "synthetic template data, not real client feedback"
    text = json.dumps(stats, indent=2)
    print(text)
    if args.stats_out:
        stats_path = Path(args.stats_out)
        stats_path.parent.mkdir(parents=True, exist_ok=True)
        stats_path.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
