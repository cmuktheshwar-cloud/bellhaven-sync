"""Step 2 - link each website location to the right CRM account and decide what (if anything) to change.

Pure logic: takes scraped locations + CRM accounts, returns proposals. Nothing here writes to the CRM.

Outcomes per website location
  MATCH        confident match, nothing to change (reported, not queued)
  RENAME       matched, but the CRM name is outdated
  ADDRESS_FIX  matched, but the CRM zip/street disagrees with the website
  REPARENT     matched, but under the wrong parent and the CHOW SOP allows moving it
  CHOW         matched, wrong parent, revenue AND outstanding AR > 0 -> keep old account,
               create a new one under Bellhaven, point old.chow_current_account at it
  DUPLICATE    several CRM accounts at the same address -> keep one, mark the rest
  NEW_ACCOUNT  location has no CRM account

Outcomes per CRM account under the Bellhaven parent that is NOT on the website
  CHOW_LINK    another owner now has an account at the same address and the old account has
               revenue + AR -> old account untouched except chow_current_account
  DUPLICATE    same, but no revenue/AR -> old account is a duplicate of the new owner's account
  NOT_ON_SITE  nothing else at that address -> status "Needs Review" with an explanation
"""
from __future__ import annotations

from collections import defaultdict
from datetime import date

from . import config
from .normalize import is_po_box, name_similarity, names_equivalent, street_key, zip5

TODAY = date.today().isoformat()
TAG = "[bellhaven-sync]"


def _note(existing: str, text: str) -> str:
    line = f"{TAG} {TODAY}: {text}"
    return f"{existing}\n{line}".strip() if existing else line


def _care_type(offerings: list[str]) -> str:
    for o in offerings:
        if o in config.CARE_TYPE_MAP:
            return config.CARE_TYPE_MAP[o]
    return offerings[0] if offerings else ""


def has_billing_history(acct: dict) -> bool:
    """CHOW SOP: revenue history AND outstanding AR > 0 means the old account must be preserved."""
    return float(acct.get("lifetime_revenue") or 0) > 0 and float(acct.get("outstanding_ar") or 0) > 0


def _crm_view(a: dict) -> dict:
    keys = ["account_id", "name", "parent_name", "billing_street", "billing_city", "billing_state",
            "billing_zip", "care_type", "status", "lifetime_revenue", "outstanding_ar"]
    return {k: a.get(k) for k in keys}


def _site_view(loc: dict) -> dict:
    return {"name": loc["name"], "street": loc["street"], "city": loc["city"], "state": loc["state"],
            "zip": loc["zip"], "care_offerings": ", ".join(loc["care_offerings"]),
            "found_on": loc["found_on"], "url": loc["url"]}


class Matcher:
    def __init__(self, locations: list[dict], accounts: list[dict], contacts: list[dict] | None = None):
        self.locations = locations
        self.accounts = accounts
        self.contact_count: dict[str, int] = defaultdict(int)
        for c in contacts or []:
            self.contact_count[c.get("account_id")] += 1

        self.parent_ids = {a["parent_id"] for a in accounts if a.get("parent_id")} | {
            a["account_id"] for a in accounts if a["name"].endswith("(Parent Account)")}
        target = [a for a in accounts if a["name"] == config.TARGET_PARENT_NAME]
        if len(target) != 1:
            raise ValueError(f"Expected exactly one '{config.TARGET_PARENT_NAME}' account, found {len(target)}")
        self.bh = target[0]
        self.bh_id = self.bh["account_id"]

        # Facilities that are still "live" records. Accounts already resolved as a duplicate
        # or CHOW'd away are history and must not be matched (this also makes re-runs safe).
        self.live = [a for a in accounts if a["account_id"] not in self.parent_ids
                     and not a.get("duplicate_of_account") and not a.get("chow_current_account")
                     and a.get("status") != "Inactive"]
        self.by_street_zip, self.by_street_city = defaultdict(list), defaultdict(list)
        for a in self.live:
            sk = street_key(a.get("billing_street"))
            self.by_street_zip[(sk, zip5(a.get("billing_zip")))].append(a)
            self.by_street_city[(sk, (a.get("billing_city") or "").lower(), a.get("billing_state"))].append(a)

    # ------------------------------------------------------------------ candidates
    def candidates(self, loc: dict) -> tuple[list[dict], str]:
        sk = street_key(loc["street"])
        found = {a["account_id"]: a for a in self.by_street_zip[(sk, loc["zip"])]}
        how = "same street address and zip"
        extra = {a["account_id"]: a for a in self.by_street_city[(sk, loc["city"].lower(), loc["state"])]}
        if extra.keys() - found.keys():
            found.update(extra)
            how = "same street address and city/state (zip differs on at least one record)"
        if not found:
            # Last resort: identical name in the same city + zip (e.g. CRM billing address is a PO Box).
            # Deliberately NOT name-only: 'Amberly Manor' exists in the CRM, but in Colorado.
            found = {a["account_id"]: a for a in self.live
                     if names_equivalent(a["name"], loc["name"])
                     and (a.get("billing_city") or "").lower() == loc["city"].lower()
                     and a.get("billing_state") == loc["state"] and zip5(a.get("billing_zip")) == loc["zip"]}
            how = "same name, city and zip (street differs)"
        return list(found.values()), how

    def pick_survivor(self, loc: dict, cands: list[dict]) -> dict:
        """Which record to keep when several CRM accounts describe one facility.
        Order: already under Bellhaven > has revenue > has AR > more contacts >
        street written exactly as on the website > closest name > lowest id (stable tiebreak)."""
        def key(a):
            return (a.get("parent_id") == self.bh_id,
                    float(a.get("lifetime_revenue") or 0),
                    float(a.get("outstanding_ar") or 0),
                    self.contact_count[a["account_id"]],
                    (a.get("billing_street") or "").strip().lower() == loc["street"].strip().lower(),
                    name_similarity(a["name"], loc["name"]))
        return sorted(cands, key=lambda a: (key(a), _neg(a["account_id"])), reverse=True)[0]

    # ------------------------------------------------------------------ main
    def run(self) -> tuple[list[dict], list[dict]]:
        proposals, matches = [], []
        matched_ids: set[str] = set()

        for loc in self.locations:
            cands, how = self.candidates(loc)
            matched_ids.update(a["account_id"] for a in cands)
            if not cands:
                proposals.append(self._new_account(loc))
                continue
            survivor = self.pick_survivor(loc, cands)
            for dup in cands:
                if dup is not survivor:
                    proposals.append(self._duplicate(dup, survivor, loc, how))
            props = self._fix_survivor(loc, survivor, how)
            proposals.extend(props)
            if not props:
                matches.append({"location": loc["name"], "account_id": survivor["account_id"],
                                "crm_name": survivor["name"], "how": how})

        for a in self.live:
            if a.get("parent_id") == self.bh_id and a["account_id"] not in matched_ids:
                proposals.append(self._not_on_site(a))
        return proposals, matches

    # ------------------------------------------------------------------ builders
    def _fix_survivor(self, loc: dict, a: dict, how: str) -> list[dict]:
        out, aid = [], a["account_id"]
        base_reasons = [f"Matched to website location on {how}."]

        if a.get("parent_id") != self.bh_id:
            current = a.get("parent_name") or "(no parent)"
            if has_billing_history(a):
                out.append(self._chow(loc, a, current, base_reasons))
                return out  # the new account gets the correct name/address; old one stays untouched
            out.append({
                "action": "REPARENT", "target": aid, "confidence": "high",
                "title": f"Move '{a['name']}' from {current} to Bellhaven",
                "reasons": base_reasons + [
                    f"Website lists it as a Bellhaven community; CRM parent is {current}.",
                    f"CHOW SOP check: lifetime_revenue={a.get('lifetime_revenue')}, "
                    f"outstanding_ar={a.get('outstanding_ar')} -> not both > 0, so re-parent directly."],
                "evidence": {"website": _site_view(loc), "crm": _crm_view(a)},
                "ops": [{"op": "patch", "account_id": aid, "fields": {
                    "parent_id": self.bh_id,
                    "note": _note(a.get("note", ""), f"Re-parented from {current} to Bellhaven (listed on Bellhaven website).")}}],
                "expect": {aid: {"parent_id": a.get("parent_id") or ""}},
            })

        if not names_equivalent(a["name"], loc["name"]):
            out.append({
                "action": "RENAME", "target": aid, "confidence": "high",
                "title": f"Rename '{a['name']}' -> '{loc['name']}'",
                "reasons": base_reasons + ["CRM name differs from the name Bellhaven uses on its website (outdated / pre-acquisition name)."],
                "evidence": {"website": _site_view(loc), "crm": _crm_view(a)},
                "ops": [{"op": "patch", "account_id": aid, "fields": {
                    "name": loc["name"],
                    "note": _note(a.get("note", ""), f"Renamed from '{a['name']}' to match Bellhaven website.")}}],
                "expect": {aid: {"name": a["name"]}},
            })

        fix, why = {}, []
        if zip5(a.get("billing_zip")) != loc["zip"]:
            fix["billing_zip"] = loc["zip"]
            why.append(f"Zip {a.get('billing_zip')} vs website {loc['zip']}.")
        if street_key(a.get("billing_street")) != street_key(loc["street"]):
            fix["billing_street"] = loc["street"]
            why.append(f"Street '{a.get('billing_street')}' vs website '{loc['street']}'."
                       + (" CRM value is a PO Box - it may be a deliberate billing address; review before approving."
                          if is_po_box(a.get("billing_street")) else ""))
        if fix:
            out.append({
                "action": "ADDRESS_FIX", "target": aid,
                "confidence": "low" if is_po_box(a.get("billing_street")) else "high",
                "title": f"Fix address on '{a['name']}': " + ", ".join(f"{k}={v}" for k, v in fix.items()),
                "reasons": base_reasons + why,
                "evidence": {"website": _site_view(loc), "crm": _crm_view(a)},
                "ops": [{"op": "patch", "account_id": aid, "fields": {
                    **fix, "note": _note(a.get("note", ""), "Address corrected to match Bellhaven website: "
                                         + ", ".join(f"{k} {a.get(k)!r} -> {v!r}" for k, v in fix.items()))}}],
                "expect": {aid: {k: a.get(k) for k in fix}},
            })
        return out

    def _chow(self, loc: dict, a: dict, current: str, base_reasons: list[str]) -> dict:
        aid = a["account_id"]
        new_fields = self._new_fields(loc, f"Created by CHOW from {aid} ({a['name']}, formerly under {current}).")
        return {
            "action": "CHOW", "target": aid, "confidence": "high",
            "title": f"Change of ownership: '{a['name']}' ({current} -> Bellhaven)",
            "reasons": base_reasons + [
                f"Website lists it as a Bellhaven community; CRM parent is {current}.",
                f"CHOW SOP: lifetime_revenue={a.get('lifetime_revenue')} AND outstanding_ar={a.get('outstanding_ar')} are both > 0, "
                "so the old account is preserved exactly as-is for billing.",
                "A new account is created under Bellhaven and the old account's chow_current_account points to it."],
            "evidence": {"website": _site_view(loc), "crm": _crm_view(a), "new_account": new_fields},
            "ops": [{"op": "create", "ref": "new", "fields": new_fields},
                    {"op": "patch", "account_id": aid, "fields": {"chow_current_account": "$new"}}],
            "expect": {aid: {"parent_id": a.get("parent_id") or "", "chow_current_account": a.get("chow_current_account") or ""}},
        }

    def _duplicate(self, dup: dict, survivor: dict, loc: dict, how: str) -> dict:
        did = dup["account_id"]
        warn = []
        if has_billing_history(dup):
            warn.append("WARNING: this record has revenue and AR - billing should confirm before it is retired.")
        return {
            "action": "DUPLICATE", "target": did, "confidence": "medium" if warn else "high",
            "title": f"Mark '{dup['name']}' ({dup.get('parent_name') or 'no parent'}) as duplicate of '{survivor['name']}'",
            "reasons": [f"Both records describe {loc['name']} ({how}).",
                        f"Survivor {survivor['account_id']} chosen because it is "
                        + ("already under Bellhaven" if survivor.get("parent_id") == self.bh_id else
                           "ranked first on revenue / AR / contacts / address / name similarity") + "."] + warn,
            "evidence": {"website": _site_view(loc), "crm": _crm_view(dup), "survivor": _crm_view(survivor)},
            "ops": [{"op": "patch", "account_id": did, "fields": {
                "duplicate_of_account": survivor["account_id"], "status": "Inactive",
                "note": _note(dup.get("note", ""), f"Duplicate of {survivor['account_id']} ({survivor['name']}) - same facility: {loc['street']}, {loc['city']}.")}}],
            "expect": {did: {"duplicate_of_account": dup.get("duplicate_of_account") or ""}},
        }

    def _new_fields(self, loc: dict, note: str) -> dict:
        return {"name": loc["name"], "parent_id": self.bh_id, "billing_street": loc["street"],
                "billing_city": loc["city"], "billing_state": loc["state"], "billing_zip": loc["zip"],
                "care_type": _care_type(loc["care_offerings"]), "phone": loc.get("phone", ""),
                "status": "Active", "note": _note("", note)}

    def _new_account(self, loc: dict) -> dict:
        city = loc["city"].lower()
        nearby = [_crm_view(a) for a in self.live if (a.get("billing_city") or "").lower() == city
                  and a.get("billing_state") == loc["state"]]
        same_name = [_crm_view(a) for a in self.live if names_equivalent(a["name"], loc["name"])]
        reasons = ["No CRM account at this street address (checked street+zip and street+city/state)."]
        if nearby:
            reasons.append("Accounts in the same city exist but at a different street address - treated as different facilities: "
                           + "; ".join(f"{n['name']} @ {n['billing_street']}" for n in nearby))
        if same_name:
            reasons.append("Same name exists elsewhere - different location, not a match: "
                           + "; ".join(f"{n['name']} @ {n['billing_city']}, {n['billing_state']}" for n in same_name))
        fields = self._new_fields(loc, f"Created from Bellhaven website listing {loc['url']}")
        return {"action": "NEW_ACCOUNT", "target": loc["slug"], "confidence": "medium" if nearby else "high",
                "title": f"Create account '{loc['name']}' ({loc['city']}, {loc['state']}) under Bellhaven",
                "reasons": reasons,
                "evidence": {"website": _site_view(loc), "new_account": fields, "nearby_crm": nearby + same_name},
                "ops": [{"op": "create", "ref": "new", "fields": fields}], "expect": {}}

    def _not_on_site(self, a: dict) -> dict:
        aid, sk, z = a["account_id"], street_key(a.get("billing_street")), zip5(a.get("billing_zip"))
        other = [o for o in self.by_street_zip[(sk, z)] if o["account_id"] != aid and o.get("parent_id") != self.bh_id]
        base = f"'{a['name']}' is under Bellhaven in the CRM but is not listed on the Bellhaven website."
        if other:
            new = sorted(other, key=lambda o: (float(o.get("lifetime_revenue") or 0), o["account_id"]), reverse=True)[0]
            owner = new.get("parent_name") or "another owner"
            if has_billing_history(a):
                return {
                    "action": "CHOW_LINK", "target": aid, "confidence": "high",
                    "title": f"Change of ownership: '{a['name']}' -> {owner} ('{new['name']}')",
                    "reasons": [base, f"{owner} already has an account at the same address: {new['name']} ({new['account_id']}).",
                                f"CHOW SOP: revenue={a.get('lifetime_revenue')} AND AR={a.get('outstanding_ar')} > 0 -> "
                                "keep old account exactly as-is; only set chow_current_account to the existing new-owner account "
                                "(no need to create one - it already exists)."],
                    "evidence": {"crm": _crm_view(a), "new_owner_account": _crm_view(new)},
                    "ops": [{"op": "patch", "account_id": aid, "fields": {"chow_current_account": new["account_id"]}}],
                    "expect": {aid: {"chow_current_account": a.get("chow_current_account") or ""}},
                }
            return {
                "action": "DUPLICATE", "target": aid, "confidence": "medium",
                "title": f"Mark '{a['name']}' as duplicate of {owner}'s '{new['name']}'",
                "reasons": [base, f"{owner} has an account at the same address; this record has no revenue+AR, so it is retired as a duplicate."],
                "evidence": {"crm": _crm_view(a), "survivor": _crm_view(new)},
                "ops": [{"op": "patch", "account_id": aid, "fields": {
                    "duplicate_of_account": new["account_id"], "status": "Inactive",
                    "note": _note(a.get("note", ""), f"Facility now owned by {owner}; duplicate of {new['account_id']}.")}}],
                "expect": {aid: {"duplicate_of_account": a.get("duplicate_of_account") or ""}},
            }
        return {
            "action": "NOT_ON_SITE", "target": aid, "confidence": "medium",
            "title": f"Flag '{a['name']}' for review - no longer on Bellhaven website",
            "reasons": [base, "No other CRM account at that address, so the new owner (if sold) is unknown. "
                        "Flagging as Needs Review rather than Inactive: closure vs. sale needs a human check."],
            "evidence": {"crm": _crm_view(a)},
            "ops": [{"op": "patch", "account_id": aid, "fields": {
                "status": "Needs Review",
                "note": _note(a.get("note", ""), "Not listed on the Bellhaven website - verify whether sold, closed or rebranded.")}}],
            "expect": {aid: {"status": a.get("status")}},
        }


def _neg(s: str) -> tuple:
    """Sort helper: with reverse=True, makes lower account ids win ties."""
    return tuple(-ord(c) for c in s)
