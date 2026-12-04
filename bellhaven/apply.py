"""Write an APPROVED proposal to the CRM. This is the only code path that writes.

Safety checks before writing:
  * re-read every account the proposal touches and confirm the fields still hold the values
    we saw when the proposal was made ("expect"). If someone changed the record in the
    meantime, the proposal is marked stale instead of overwriting their change.
"""
from __future__ import annotations

from .crm import CRMClient


class StaleProposal(RuntimeError):
    pass


def _unwrap(body: dict) -> dict:
    return body.get("data", body) if isinstance(body, dict) else body


def check_expectations(crm: CRMClient, expect: dict) -> None:
    for account_id, fields in expect.items():
        current = _unwrap(crm.get_account(account_id))
        for field, expected in fields.items():
            now_val = current.get(field) or ""
            if str(now_val) != str(expected or ""):
                raise StaleProposal(f"{account_id}.{field} is now {now_val!r}, expected {expected!r} - re-run the pipeline.")


def _append_note(crm: CRMClient, account_id: str, proposed_note: str) -> str:
    """The proposal's note is 'note as it was when proposed' + one new line. Several proposals for the
    same account were all built from that same old note, so writing it as-is would erase lines that
    earlier approvals added. Instead, append only the new line to the note as it is in the CRM *now*."""
    new_line = proposed_note.splitlines()[-1] if proposed_note else ""
    current = (_unwrap(crm.get_account(account_id)).get("note") or "").rstrip()
    if not new_line or new_line in current.splitlines():
        return current or new_line
    return f"{current}\n{new_line}" if current else new_line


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
            if "note" in fields:
                fields["note"] = _append_note(crm, op["account_id"], fields["note"])
            crm.update_account(op["account_id"], fields)
            log.append({"op": "patch", "account_id": op["account_id"], "fields": fields})
        else:
            raise ValueError(f"Unknown op {op['op']}")
    return {"applied": log}
