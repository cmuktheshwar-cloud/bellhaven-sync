"""Tests run offline against a snapshot of the real website + CRM data (tests/fixtures/real_snapshot.json).

    python -m pytest -q
"""
import copy
import json
from pathlib import Path

import pytest

from bellhaven.apply import StaleProposal, apply_proposal, undo_proposal
from bellhaven.matcher import Matcher, has_billing_history
from bellhaven.normalize import names_equivalent, street_key
from bellhaven.scraper import parse_detail
from bellhaven.store import Store

FIX = json.loads((Path(__file__).parent / "fixtures" / "real_snapshot.json").read_text())


def run(accounts=None):
    props, matches = Matcher(FIX["locations"], accounts or FIX["accounts"], FIX["contacts"]).run()
    return {(p["action"], p["target"]): p for p in props}, matches


# ---------------------------------------------------------------- normalization
@pytest.mark.parametrize("a,b", [
    ("199 Barks Road West", "199 Barks Rd W"),
    ("4850 Northwest Sylvania Avenue", "4850 NW Sylvania Ave"),
    ("3313 Wilmington Pk", "3313 Wilmington Pike"),
])
def test_street_normalization(a, b):
    assert street_key(a) == street_key(b)


@pytest.mark.parametrize("a,b,same", [
    ("Bellhaven Health Care Center of Ashland", "Bellhaven Healthcare Centre of Ashland", True),
    ("Bellhaven Rehab and Nursing of Grove City", "Bellhaven Rehabilitation & Nursing of Grove City", True),
    ("Arbors at Bellhaven Dayton", "The Arbors at Bellhaven - Dayton", True),
    ("Bellhaven of New Carlisle", "Bellhaven of Carlisle", False),
    ("Riverbend Manor Care Center", "Bellhaven of Chagrin Falls", False),
])
def test_name_equivalence(a, b, same):
    assert names_equivalent(a, b) is same


# ---------------------------------------------------------------- scraper
def test_parse_detail_page():
    html = """<html><body><main><h1>Bellhaven of Maplewood</h1><dl>
      <dt>Address</dt><dd>210 Orchard Lane<br>Maplewood, OH 44280</dd>
      <dt>Care Offerings</dt><dd><span class="badge">Assisted Living</span><span class="badge">Memory Support</span></dd>
      <dt>Phone</dt><dd>(614) 250-9447</dd></dl></main></body></html>"""
    loc = parse_detail(html, "https://x/communities/bellhaven-of-maplewood", "directory")
    assert (loc.street, loc.city, loc.state, loc.zip) == ("210 Orchard Lane", "Maplewood", "OH", "44280")
    assert loc.care_offerings == ["Assisted Living", "Memory Support"]


# ---------------------------------------------------------------- matching on the real data
def test_confident_matches_need_no_change():
    props, matches = run()
    matched = {m["location"] for m in matches}
    assert "Bellhaven Healthcare Centre of Ashland" in matched       # cosmetic name difference only
    assert "Bellhaven of Maplewood" in matched                         # not confused with 'Maplewood Senior Care Center'
    assert not any(t == "001J8DYYV" for _, t in props)


def test_chow_sop_revenue_and_ar():
    props, _ = run()
    for aid in ("001WSXZZB", "001CRBLFT"):                            # Tiffin, Marietta: revenue AND AR > 0
        p = props[("CHOW", aid)]
        assert p["ops"][0]["op"] == "create" and p["ops"][0]["fields"]["parent_id"] == "P_BH"
        assert p["ops"][1] == {"op": "patch", "account_id": aid, "fields": {"chow_current_account": "$new"}}
        assert ("REPARENT", aid) not in props and ("RENAME", aid) not in props   # old account untouched
    # Lima has revenue but AR = 0 -> plain re-parent
    assert ("REPARENT", "0019MB6KL") in props and ("CHOW", "0019MB6KL") not in props
    # Findlay: homepage-only location, no parent, AR = 0 -> re-parent
    assert ("REPARENT", "001YCZ4YM") in props


def test_sold_facility_links_to_existing_new_owner_account():
    props, _ = run()
    p = props[("CHOW_LINK", "001Z2LGDM")]                             # Sandusky -> Millstone
    assert p["ops"] == [{"op": "patch", "account_id": "001Z2LGDM", "fields": {"chow_current_account": "00163BVK3"}}]


def test_duplicates_keep_bellhaven_record():
    props, _ = run()
    for dup, survivor in [("001LTSN24", "001KB8932"), ("001SZLZHH", "001YHN220"),
                          ("001LA9HTX", "001AGG1S5"), ("001KM4FHM", "001AGG1S5"), ("00115UA71", "0012ZTRE6")]:
        f = props[("DUPLICATE", dup)]["ops"][0]["fields"]
        assert f["duplicate_of_account"] == survivor and f["status"] == "Inactive"


def test_traps_become_new_accounts_not_false_matches():
    props, _ = run()
    for slug in ("amberly-manor", "bellhaven-of-carlisle", "bellhaven-at-union-square", "bellhaven-of-batavia"):
        assert ("NEW_ACCOUNT", slug) in props


def test_po_box_address_is_low_confidence():
    props, _ = run()
    assert props[("ADDRESS_FIX", "001EPSLSV")]["confidence"] == "low"
    assert props[("ADDRESS_FIX", "001L09P4F")]["ops"][0]["fields"]["billing_zip"] == "45662"


def test_billing_history_rule():
    assert has_billing_history({"lifetime_revenue": 1, "outstanding_ar": 1})
    assert not has_billing_history({"lifetime_revenue": 1, "outstanding_ar": 0})
    assert not has_billing_history({"lifetime_revenue": 0, "outstanding_ar": 5})


# ---------------------------------------------------------------- end to end with a fake CRM
class FakeCRM:
    def __init__(self, accounts):
        self.accounts = {a["account_id"]: copy.deepcopy(a) for a in accounts}
        self.n = 0

    def get_account(self, aid):
        return copy.deepcopy(self.accounts[aid])

    def update_account(self, aid, fields):
        self.accounts[aid].update(fields)
        parents = {a["account_id"]: a["name"] for a in self.accounts.values()}
        self.accounts[aid]["parent_name"] = parents.get(self.accounts[aid].get("parent_id"), "")
        return self.accounts[aid]

    def create_account(self, fields):
        self.n += 1
        aid = f"NEW{self.n:03d}"
        base = {k: "" for k in ("chow_current_account", "duplicate_of_account", "parent_name")}
        self.accounts[aid] = {**base, "lifetime_revenue": 0, "outstanding_ar": 0, **fields, "account_id": aid}
        self.update_account(aid, {})
        return {"data": self.accounts[aid]}


def test_approve_all_then_rerun_proposes_nothing(tmp_path):
    crm, store = FakeCRM(FIX["accounts"]), Store(tmp_path / "s.db")
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    store.sync(props)
    reject_key = next(p["key"] for p in store.list(("pending",)) if p["target"] == "001EPSLSV")
    store.decide(reject_key, "rejected", "PO Box is the billing address")
    for p in store.list(("pending",)):
        store.decide(p["key"], "approved", "", apply_proposal(crm, p["payload"]))

    # CHOW: old account preserved, new one under Bellhaven
    old = crm.accounts["001WSXZZB"]
    assert old["parent_id"] == "P_CT" and old["chow_current_account"].startswith("NEW")
    assert crm.accounts[old["chow_current_account"]]["parent_id"] == "P_BH"

    # second run: everything is either fixed in the CRM or already decided
    props2, matches2 = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    result = store.sync(props2)
    assert result["new"] == 0, [p["title"] for p in props2]
    assert len(matches2) == 35 - 1   # every location matches; Ashtabula only has the rejected PO-box proposal


def test_two_approvals_on_one_account_keep_both_note_lines():
    crm = FakeCRM(FIX["accounts"])
    crm.accounts["001CAE2X4"]["note"] = "Written by a person."
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    for action in ("REPARENT", "RENAME"):                              # Kettering gets both
        apply_proposal(crm, next(p for p in props if p["action"] == action and p["target"] == "001CAE2X4"))
    lines = crm.accounts["001CAE2X4"]["note"].splitlines()
    assert lines[0] == "Written by a person."
    assert any("Re-parented" in l for l in lines) and any("Renamed" in l for l in lines)
    assert len(lines) == 3


def test_undo_restores_crm_and_requeues(tmp_path):
    crm, store = FakeCRM(FIX["accounts"]), Store(tmp_path / "s.db")
    original = copy.deepcopy(crm.accounts)
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    store.sync(props)
    picked = [p for p in store.list(("pending",)) if (p["action"], p["target"]) in {
        ("CHOW", "001WSXZZB"), ("RENAME", "001CAE2X4"), ("REPARENT", "001CAE2X4"),
        ("DUPLICATE", "001LTSN24"), ("NOT_ON_SITE", "0017DTQP7"), ("NEW_ACCOUNT", "amberly-manor")}]
    assert len(picked) == 6
    for p in picked:
        store.decide(p["key"], "approved", "", apply_proposal(crm, p["payload"]))
    for p in reversed(store.list(("approved",))):
        undo_proposal(crm, p["payload"], p["result"])
        store.reopen(p["key"])

    for aid, before in original.items():                              # every tracked field is back
        for k in ("name", "parent_id", "status", "chow_current_account", "duplicate_of_account", "billing_street"):
            assert crm.accounts[aid].get(k) == before.get(k), (aid, k)
    created = [a for aid, a in crm.accounts.items() if aid.startswith("NEW")]
    assert created and all(a["status"] == "Inactive" and "undone" in a["note"] for a in created)

    # the next run proposes the same items again and they are simply pending - nothing new, nothing lost
    props2, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    assert store.sync(props2)["new"] == 0
    assert len(store.list(("pending",))) == len(props)


def test_reapprove_after_undo_reuses_the_same_account():
    crm = FakeCRM(FIX["accounts"])
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    for action, target in (("CHOW", "001WSXZZB"), ("NEW_ACCOUNT", "amberly-manor")):
        p = next(p for p in props if p["action"] == action and p["target"] == target)
        first = apply_proposal(crm, p)
        made = first["applied"][0]["account_id"]
        undone = undo_proposal(crm, p, first)
        assert crm.accounts[made]["status"] == "Inactive"

        again = apply_proposal(crm, p, reuse=undone["retired_accounts"])
        assert again["applied"][0]["account_id"] == made and again["applied"][0]["reused"]
        acct = crm.accounts[made]
        assert acct["status"] == "Active" and acct["parent_id"] == "P_BH"
        assert "undone" in acct["note"] and acct["note"].count("[bellhaven-sync]") == 3   # created, undone, re-approved
        if action == "CHOW":
            assert crm.accounts[target]["chow_current_account"] == made
    assert sum(aid.startswith("NEW") for aid in crm.accounts) == 2        # one per proposal, never a second copy


def test_reuse_skipped_if_undone_account_was_touched():
    crm = FakeCRM(FIX["accounts"])
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    p = next(p for p in props if p["action"] == "NEW_ACCOUNT" and p["target"] == "amberly-manor")
    first = apply_proposal(crm, p)
    undone = undo_proposal(crm, p, first)
    crm.accounts[first["applied"][0]["account_id"]]["status"] = "Active"   # someone revived it by hand
    again = apply_proposal(crm, p, reuse=undone["retired_accounts"])
    assert not again["applied"][0].get("reused")


def test_undo_of_approval_recorded_before_undo_existed():
    """Approvals made before 'before' values were stored still undo, using the proposal's expect/evidence."""
    crm = FakeCRM(FIX["accounts"])
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    p = next(p for p in props if p["action"] == "CHOW" and p["target"] == "001CRBLFT")
    result = apply_proposal(crm, p)
    for op in result["applied"]:
        op.pop("before", None)
    undo_proposal(crm, p, result)
    assert crm.accounts["001CRBLFT"]["chow_current_account"] == ""


def test_undo_refuses_when_record_changed_after_approval():
    crm = FakeCRM(FIX["accounts"])
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    p = next(p for p in props if p["action"] == "RENAME" and p["target"] == "001C1Q0G7")
    result = apply_proposal(crm, p)
    crm.accounts["001C1Q0G7"]["name"] = "Edited by someone after approval"
    with pytest.raises(StaleProposal):
        undo_proposal(crm, p, result)
    assert crm.accounts["001C1Q0G7"]["name"] == "Edited by someone after approval"


def test_stale_guard_blocks_overwrite():
    crm = FakeCRM(FIX["accounts"])
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    p = next(p for p in props if p["action"] == "RENAME" and p["target"] == "001C1Q0G7")
    crm.accounts["001C1Q0G7"]["name"] = "Someone renamed it meanwhile"
    with pytest.raises(StaleProposal):
        apply_proposal(crm, p)


def test_undo_twice_note_ends_with_latest_state():
    crm = FakeCRM(FIX["accounts"])
    props, _ = Matcher(FIX["locations"], list(crm.accounts.values()), FIX["contacts"]).run()
    p = next(p for p in props if p["action"] == "NEW_ACCOUNT" and p["target"] == "amberly-manor")
    r1 = apply_proposal(crm, p)
    u1 = undo_proposal(crm, p, r1)
    r2 = apply_proposal(crm, p, reuse=u1["retired_accounts"])
    undo_proposal(crm, p, r2)
    acct = crm.accounts[r1["applied"][0]["account_id"]]
    assert acct["status"] == "Inactive" and "undone" in acct["note"].splitlines()[-1]
