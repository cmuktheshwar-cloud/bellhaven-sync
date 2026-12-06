"""Write an APPROVED proposal to the CRM, or undo one. This is the only code path that writes.

Safety checks before writing:
  * re-read every account the proposal touches and confirm the fields still hold the values
    we saw when the proposal was made ("expect"). If someone changed the record in the
    meantime, the proposal is marked stale instead of overwriting their change.
  * every write records the values it replaced ("before"), so an approval can be undone.
"""
from __future__ import annotations

from datetime import date

from .crm import CRMClient

TAG = "[bellhaven-sync]"


class StaleProposal(RuntimeError):
    pass


def _unwrap(body: dict) -> dict:
    return body.get("data", body) if isinstance(body, dict) else body


def _current(crm: CRMClient, account_id: str) -> dict:
    return _unwrap(crm.get_account(account_id))


def check_expectations(crm: CRMClient, expect: dict) -> None:
    for account_id, fields in expect.items():
        current = _current(crm, account_id)
        for field, expected in fields.items():
            now_val = current.get(field) or ""
            if str(now_val) != str(expected or ""):
                raise StaleProposal(f"{account_id}.{field} is now {now_val!r}, expected {expected!r} - re-run the pipeline.")


def _with_line(current_note: str, new_line: str) -> str:
    current = (current_note or "").rstrip()
    if not new_line or new_line in current.splitlines():
        return current or new_line
    return f"{current}\n{new_line}" if current else new_line


def _append_note(crm: CRMClient, account_id: str, proposed_note: str) -> str:
    """The proposal's note is 'note as it was when proposed' + one new line. Several proposals for the
    same account were all built from that same old note, so writing it as-is would erase lines that
    earlier approvals added. Instead, append only the new line to the note as it is in the CRM *now*."""
    new_line = proposed_note.splitlines()[-1] if proposed_note else ""
    return _with_line(_current(crm, account_id).get("note"), new_line)


def apply_proposal(crm: CRMClient, payload: dict) -> dict:
    check_expectations(crm, payload.get("expect", {}))
    refs: dict[str, str] = {}
    log = []
    for op in payload["ops"]:
        fields = {k: (refs[v[1:]] if isinstance(v, str) and v.startswith("$") else v)
                  for k, v in op.get("fields", {}).items()}
        if op["op"] == "create":
            created = _unwrap(crm.create_account(fields))
            new_id = created.get("account_id") or created.get("id")
            if not new_id:
                raise RuntimeError(f"Create returned no account id: {created}")
            refs[op.get("ref", "new")] = new_id
            log.append({"op": "create", "account_id": new_id, "fields": fields})
        elif op["op"] == "patch":
            current = _current(crm, op["account_id"])
            before = {k: current.get(k) or "" for k in fields if k != "note"}
            if "note" in fields:
                fields["note"] = _append_note(crm, op["account_id"], fields["note"])
            crm.update_account(op["account_id"], fields)
            log.append({"op": "patch", "account_id": op["account_id"], "fields": fields, "before": before})
        else:
            raise ValueError(f"Unknown op {op['op']}")
    return {"applied": log}


def _before_values(op: dict, payload: dict) -> dict:
    """Values a patch replaced. Recorded at write time; for approvals made before that was recorded,
    fall back to what the proposal expected / the CRM record shown as evidence."""
    if "before" in op:
        return op["before"]
    expect = payload.get("expect", {}).get(op["account_id"], {})
    crm_view = payload.get("evidence", {}).get("crm") or {}
    if crm_view.get("account_id") != op["account_id"]:
        crm_view = {}
    out = {}
    for k in op["fields"]:
        if k == "note":
            continue
        if k in expect:
            out[k] = expect[k] or ""
        elif k in crm_view:
            out[k] = crm_view[k] or ""
        else:
            raise RuntimeError(f"Cannot undo: previous value of {op['account_id']}.{k} is unknown.")
    return out


def undo_proposal(crm: CRMClient, payload: dict, result: dict) -> dict:
    """Reverse an approved proposal, newest write first.

    * patched fields go back to their previous values (only if they still hold what we wrote -
      if someone changed them since, nothing is touched);
    * an account we created cannot be deleted (the API has no delete), so it is marked Inactive
      with a note saying it was created in error.
    Every reverted account gets a dated note line, so the CRM shows what happened.
    """
    applied = (result or {}).get("applied", [])
    if not applied:
        raise RuntimeError("Nothing recorded for this approval, so there is nothing to undo.")
    stamp = f"{TAG} {date.today().isoformat()}:"

    # 1. check everything first, so an undo is all-or-nothing
    plan = []
    for op in reversed(applied):
        current = _current(crm, op["account_id"])
        if op["op"] == "patch":
            before = _before_values(op, payload)
            for k in before:
                if str(current.get(k) or "") != str(op["fields"][k] or ""):
                    raise StaleProposal(f"{op['account_id']}.{k} was changed after approval "
                                        f"(now {current.get(k)!r}) - not undoing; fix it by hand in the CRM.")
            plan.append((op, current, before))
        else:
            plan.append((op, current, None))

    # 2. write
    log = []
    for op, current, before in plan:
        aid = op["account_id"]
        if op["op"] == "patch":
            changes = ", ".join(f"{k} back to {v!r}" for k, v in before.items())
            fields = {**before, "note": _with_line(current.get("note"), f"{stamp} Undid an approved change by reviewer: {changes}.")}
        else:
            fields = {"status": "Inactive",
                      "note": _with_line(current.get("note"), f"{stamp} Created in error and undone by reviewer - not a real account; ignore.")}
        crm.update_account(aid, fields)
        log.append({"op": "patch", "account_id": aid, "fields": fields})
    return {"undone": log}
