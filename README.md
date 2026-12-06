# bellhaven-sync

Keeps the CRM's picture of **who owns which Bellhaven Senior Living facility** in line with
Bellhaven's own website. It runs daily, proposes changes with evidence, and writes to the CRM
**only** when a reviewer approves.

```
 website ──scrape──┐
                   ├─► matcher ─► proposals ─► review app ─(approve)─► CRM API
 CRM API ──read────┘   (pure logic)   (SQLite)    (Flask)
```

## Run it

```bash
python -m venv .venv
.venv\Scripts\activate            # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
copy .env.example .env            # then paste your token into .env
python -m pytest -q               # 25 offline tests against a snapshot of the real data
python run_pipeline.py --dry-run  # see what it would propose
python run_pipeline.py            # queue proposals
python app.py                     # review at http://127.0.0.1:5000  ("Bellhaven Account Review")
```

The token is read from `.env` (never committed; see `.gitignore`). `state.db`, the decision log, is
also local-only.

On the live data, one run reads 35 website locations and 121 CRM accounts and produces
**20 confident matches** (nothing to change) and **27 proposals**: 7 duplicates, 5 renames,
4 re-parents, 4 new accounts, 2 CHOWs, 2 address fixes, 2 not-on-site, 1 CHOW link.

## What the website and CRM looked like (findings)

* The site lists **34 communities** across 3 directory pages, plus **Bellhaven Meadows of Findlay**,
  which is featured on the homepage but not in the directory. The scraper crawls both.
* The About page explains the history: Bellhaven absorbed **Harborview Care Group** (2025) and
  **some Cedar Trail communities** (2026). Most problems trace back to those deals.
* The CRM has ~120 accounts; 29 sit under the Bellhaven parent.

## Matching logic

**Primary key: the street address.** Facility names change on every acquisition, but buildings don't move.
Streets are normalized (`Road→RD`, `West→W`, `Northwest→NW`, `Pk→PIKE` …) and matched on
**street + zip**, or **street + city/state** (this catches a wrong zip). Only if neither hits do I
fall back to **same name + city + zip** (this catches a CRM billing address that is a PO Box).

I deliberately **never match on name alone**. The data has traps for that:
*Amberly Manor* exists in the CRM, but it's in Colorado, not Hudson, OH. *Bellhaven of Carlisle* (PA)
is not *Bellhaven of New Carlisle* (OH). *Union Square Senior Living* is in New Albany but at a
different street, under a different parent.

When several live accounts share an address, the **survivor** is chosen in this order:
already under Bellhaven → has revenue → has AR → more contacts → street written exactly as on
the website → closest name → lowest id (a stable tiebreak). The rest become duplicates.

| Outcome | Rule | CRM write |
|---|---|---|
| Confident match | address matches, right parent, name same apart from cosmetic differences | none |
| `RENAME` | name differs beyond cosmetics (`Centre/Center`, `of/at`, `&/and` ignored) | `name` |
| `ADDRESS_FIX` | zip or street differs | address fields (PO Box → flagged *low* confidence) |
| `REPARENT` | wrong/no parent, **not** (revenue > 0 AND AR > 0) | `parent_id` |
| `CHOW` | wrong parent **and** revenue > 0 **and** AR > 0 | create new account under Bellhaven; old account: only `chow_current_account` |
| `DUPLICATE` | extra record at the same address | `duplicate_of_account` = survivor, `status` = Inactive |
| `NEW_ACCOUNT` | no account at that address | create under Bellhaven |
| `CHOW_LINK` | under Bellhaven, not on site, another owner already has an account at the address, old has revenue + AR | old account: only `chow_current_account` = that existing account |
| `NOT_ON_SITE` | under Bellhaven, not on site, nothing else at the address | `status` = Needs Review + note |

Every re-parent, rename, address fix, duplicate, new account and not-on-site write adds a dated
`[bellhaven-sync]` line to `note`, so anyone looking at the CRM can see what changed and why. The
line is **appended to the note as it is in the CRM at the moment of writing**, so several approvals on
one account (e.g. Kettering: re-parent *and* rename) and notes typed by people are all kept.
The one exception is deliberate: on a CHOW / CHOW_LINK the old account gets only
`chow_current_account` and nothing else, as the SOP requires. On a CHOW the new Bellhaven account
carries the explanatory note; on a CHOW_LINK the reason is kept in the review app's decision log.

### The CHOW SOP

`has_billing_history()` is the single place the rule lives: revenue > 0 **and** AR > 0.
* **Tiffin** (84,000 / 12,400) and **Marietta** (51,250 / 3,800), both still under Cedar Trail → old
  account left exactly as-is; new Bellhaven account created; old `chow_current_account` → new id.
* **Crossings of Lima** has revenue but AR = 0 → re-parented directly. **Meadows of Findlay**
  (no parent, AR = 0) → re-parented directly.
* **Sandusky** is the reverse case: under Bellhaven in the CRM, gone from the website, and a
  *Millstone* account already exists at the same address. It has revenue + AR, so the old account is
  preserved and `chow_current_account` points to the **existing** Millstone account. I don't create a
  third record.

### Judgment calls (worth a reviewer's eye)

* **Kettering**: three accounts at 3313 Wilmington Pike (Harborview, Cedar Trail, no parent) with no
  revenue or contacts. Survivor = *Kettering Care Centre* (Harborview, which Bellhaven acquired) by the
  tiebreak rules; re-parent + rename it, retire the other two as duplicates.
* **Ashtabula**: CRM street is `PO Box 517`. A PO Box is often a deliberate billing address, so the
  street fix is proposed as **low confidence**; a reviewer should reject it unless billing confirms the
  PO Box is wrong.
* **Alliance, Coldwater**: under Bellhaven, not on the site, no other record at the address. Could be a
  sale, a closure, or the website lagging, so → **Needs Review**, not Inactive.
* `care_type` is not overwritten: the website's labels (*Short-Term Rehabilitation & Nursing*,
  *Memory Support*) map 1:1 to the CRM picklist (*Skilled Nursing*, *Memory Care*), and multi-offering
  sites don't fit a single field. The mapping is only used to fill in new accounts.

## The review app (Bellhaven Account Review)

`python app.py` → http://127.0.0.1:5000. It is styled like the CRM browser (same colours, table and
status pills) so it feels like part of the same system.

* **One row per proposal**: Action · Proposal · Account · Change · Confidence · Approve / Reject.
* **Proposal** shows a plain-English heading (*Change of ownership*, *Duplicate record*, *Update name*,
  *Move under Bellhaven* …) with the specifics underneath, e.g.
  *'Bellhaven of Marietta' (Cedar Trail Communities → Bellhaven)*.
* **Hover over a proposal** for a scrollable card with everything behind it: what the action means,
  the matcher's reasons, the website and CRM records side by side, and the exact fields that will be
  written.
* **Account and Change use names, not ids**: *parent → Bellhaven Senior Living*,
  *duplicate of → Kettering Care Centre*. The account id is shown underneath and links to the record in the CRM.
* **Confidence** shows only *medium* / *low*; a blank cell means high. What lowers it:
  a duplicate that still has revenue + AR (billing should confirm), a new account in a city that
  already has other accounts (possible missed match), not-on-site (sold vs closed is unknown), and an
  address fix over a PO Box.
* **Approve** asks for confirmation before writing. **Reject** asks for an optional reason, saved with
  the decision.
* **Filters**: by action (with counts) and a search box for name or id. The **Decided** tab adds status
  filters (approved / rejected / failed / stale).
* **Changed your mind?** On the Decided tab, a rejected / stale / failed item has **Back to queue**
  (nothing was written, so it just returns). An approved item has **Undo**: the CRM fields go back to
  the values they had before the approval, and the item returns to the queue. The API has no delete,
  so an account the approval *created* is marked **Inactive** with a note saying it was created in
  error (the same way the brief says to retire duplicates). Undo is all-or-nothing, and it refuses to
  touch a field someone edited after the approval.
* **Approving again after an Undo reuses that same account**: it is reactivated and updated instead of
  creating another, so undo → approve leaves exactly one account, the same end state as approving
  once. Its note records the history (created → undone → reactivated). It is only reused while it is
  still Inactive with our undo note; if someone has touched it, a fresh account is created.
* Times are shown in local time (stored in UTC).
* The header states the rule: *the CRM changes only when you click Approve*.

## Safety and re-runs

* The pipeline **never writes**; only the Approve button does (`bellhaven/apply.py` is the single write path).
* Each proposal has a stable key (action + target + field changes, ignoring dated notes).
  **Approved and rejected keys are never re-queued**; a rejected item stays rejected tomorrow.
* After an approval the CRM itself changes, so the next run doesn't see the problem any more.
  Accounts already marked duplicate / CHOW'd / Inactive are treated as history, not matched again.
* **Stale guard:** before writing, the app re-reads each account and checks the fields still hold the
  values the proposal was based on. If someone edited the record meanwhile, nothing is written.
* Pending proposals that a later run no longer produces are marked `stale`.
* **Notes are never overwritten:** each write re-reads the account's current note and appends one line
  (see above).
* **Every write records the values it replaced**, which is what makes Undo possible.
* Tested: `test_approve_all_then_rerun_proposes_nothing` approves everything against a fake CRM,
  re-runs, and asserts zero new proposals. `test_two_approvals_on_one_account_keep_both_note_lines`
  approves two changes on Kettering and checks that the person's note and both audit lines survive.
  `test_undo_restores_crm_and_requeues` approves one of each kind of change, undoes them all, checks
  the CRM matches its original state, and checks the next run re-queues nothing new.
  `test_reapprove_after_undo_reuses_the_same_account` checks undo → approve never leaves a second copy.

## Schedule

`schedule.cron` (cron entry) and `.github/workflows/daily-sync.yml` (GitHub Actions: runs the tests
first, then the pipeline). The workflow needs the token as a repository secret named `BH_TOKEN`
(Settings → Secrets and variables → Actions). The decision log (`state.db`) has to persist between
runs; in production it would be a shared database that the review app also uses.

## How I used AI, and how I checked it

<!-- EDIT THIS IN YOUR OWN WORDS before submitting. Be specific and honest. -->
* Used Claude to explore the site and API, draft the scraper, matcher, app and tests.
* Verified by: reading every Bellhaven-related CRM record myself and classifying each case by hand
  *before* trusting the matcher; then encoding those expected outcomes as tests on a snapshot of the
  real data (`tests/fixtures/real_snapshot.json`), so the logic is checked against known answers,
  not eyeballed.
* Caught/changed: <!-- e.g. something the AI got wrong that you fixed -->

## Time spent

<!-- Fill in honestly, e.g. "~2h 15m" -->

## What I'd do next

* Group the review queue by facility, so a building with several proposals (Kettering has four) is
  decided in one place.
* Bulk approve for routine, high-confidence items, with one confirmation listing every write.
* Put the review app behind a login before hosting it anywhere but a reviewer's own machine (CRM links
  carry the token in the URL).
* Track ownership history (effective dates) rather than only the current parent.
* Alert in Slack when a run produces proposals, with a link to the queue.
* Use phone/administrator from the website as secondary match signals.
