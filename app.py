"""Step 3 - review app. Run:  python app.py   then open http://127.0.0.1:5000

A reviewer sees each proposed change with its evidence and approves or rejects it.
Approve -> written to the CRM through the API. Reject -> recorded, never re-proposed.
Nothing is written without an approval click.
"""
import json
import re
from collections import Counter
from datetime import datetime, timezone

from flask import Flask, redirect, render_template_string, request, url_for

from bellhaven import config
from bellhaven.apply import StaleProposal, apply_proposal, undo_proposal
from bellhaven.crm import CRMClient
from bellhaven.store import Store

app = Flask(__name__)
store = Store(config.DB_PATH)

ACTION_HELP = {
    "CHOW": "Change of ownership (SOP: revenue + AR > 0) - new account under Bellhaven, old one preserved",
    "CHOW_LINK": "Sold to another owner who already has an account - old account preserved and linked",
    "REPARENT": "Wrong parent - move under Bellhaven",
    "RENAME": "Outdated name",
    "ADDRESS_FIX": "Address disagrees with website",
    "DUPLICATE": "Duplicate record - mark Inactive and point to the surviving account",
    "NEW_ACCOUNT": "On the website, missing from the CRM",
    "NOT_ON_SITE": "Under Bellhaven in CRM but no longer on the website",
}

# Styled to match the Meridian CRM browser (same palette, table and pill styles).
PAGE = """
<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Bellhaven Account Review</title>
<style>
 :root{--blue:#1b4f72;--bg:#eef1f4;--ink:#22303a;--line:#d5dce2;--muted:#64748b}
 *{box-sizing:border-box}
 body{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Arial,sans-serif;font-size:14px}
 .topbar{background:var(--blue);color:#fff;padding:10px 20px;display:flex;align-items:center;gap:16px;flex-wrap:wrap}
 .topbar b{font-size:15px} .topbar .ro{background:rgba(255,255,255,.18);font-size:11.5px;padding:3px 10px;border-radius:999px}
 .topbar a{color:#cfe3f3;text-decoration:none;font-size:13px} .topbar a.on{color:#fff;font-weight:600;text-decoration:underline;text-underline-offset:4px}
 .topbar .run{margin-left:auto;font-size:12px;color:#cfe3f3}
 .wrap{margin:0 auto;padding:22px 28px 70px}
 h1{font-size:22px;margin:4px 0 2px} .muted{color:var(--muted)}
 .searchrow{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin:14px 0 16px}
 input[type=text]{padding:6px 10px;border:1px solid #b9c4cd;border-radius:5px;font-size:13px}
 .chip{font-size:12.5px;padding:5px 11px;border-radius:999px;background:#fff;border:1px solid var(--line);color:var(--ink);text-decoration:none}
 .chip.on{background:var(--blue);color:#fff;border-color:var(--blue)}
 .tablebox{background:#fff;border:1px solid var(--line);border-radius:6px;overflow-x:auto}
 table{border-collapse:collapse;width:100%}
 th{text-align:left;font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);padding:9px 12px;border-bottom:2px solid var(--line);white-space:nowrap;background:#f7f9fa}
 td{padding:7px 12px;border-bottom:1px solid #e8edf1;vertical-align:middle;white-space:nowrap}
 tr.main:hover td{background:#f7fafc}
 td.t{white-space:normal;min-width:260px} td.chg{white-space:normal;font-size:12.5px;max-width:380px} td.chg div{line-height:1.45} td.chg .k{color:var(--muted)}
 td.acct{white-space:normal;min-width:180px} td.acct .id{display:block;font-size:11px;color:var(--muted);font-weight:400}
 td a{color:var(--blue);text-decoration:none;font-weight:600}
 .status{display:inline-block;font-size:11px;font-weight:600;border-radius:999px;padding:2px 9px}
 .a-CHOW,.a-CHOW_LINK{background:#e8e4f5;color:#5b3fa8} .a-REPARENT{background:#dceaf5;color:#1b4f72}
 .a-DUPLICATE{background:#f1e4e4;color:#9c3a3a} .a-RENAME,.a-ADDRESS_FIX{background:#eef2f5;color:#334155}
 .a-NEW_ACCOUNT{background:#e2f2e6;color:#1e6e46} .a-NOT_ON_SITE{background:#f6ecd9;color:#8a5a10}
 .c-high{background:#e2f2e6;color:#1e6e46}.c-medium{background:#f6ecd9;color:#8a5a10}.c-low{background:#f1e4e4;color:#9c3a3a}
 .s-approved{background:#e2f2e6;color:#1e6e46}.s-rejected,.s-failed{background:#f1e4e4;color:#9c3a3a}.s-stale{background:#eef2f5;color:#64748b}
 form.act{display:flex;gap:6px;align-items:center;margin:0} form.act input{width:150px}
 button{padding:6px 13px;border:0;border-radius:5px;font-size:12.5px;font-weight:600;cursor:pointer}
 .ok{background:#1e6e46;color:#fff}.ok:hover{background:#185a39} .no{background:#fff;color:#9c3a3a;border:1px solid #e0c4c4}.no:hover{background:#f9eeee}
 tr.det td{background:#fafbfc;white-space:normal;padding:12px 18px 16px 44px}
 #tip{position:fixed;z-index:50;display:none;width:640px;max-width:calc(100vw - 16px);max-height:70vh;overflow-y:auto;overscroll-behavior:contain;background:#fff;border:1px solid var(--line);border-left:4px solid var(--blue);border-radius:6px;box-shadow:0 8px 28px rgba(15,35,52,.18);padding:12px 16px;font-size:12.5px}
 #tip h3{margin:0 0 2px;font-size:14px} #tip .help{color:var(--muted);margin-bottom:8px}
 #tip ul{margin:0 0 8px 16px;padding:0} #tip .ev{gap:12px}
 #tip .ev table{font-size:11.5px} #tip .ev th,#tip .ev td{padding:2px 6px}
 td.t{cursor:help} td.t .ph{font-weight:600} td.t .pd{color:#475569;font-size:13px;margin-top:2px}
 td.t:hover .ph{color:var(--blue);text-decoration:underline dotted;text-underline-offset:3px}
 tr.det ul{margin:0 0 10px 16px;padding:0;font-size:13px}
 .ev{display:flex;gap:18px;flex-wrap:wrap}
 .ev table{width:auto;font-size:12px;background:#fff;border:1px solid var(--line)} .ev th,.ev td{padding:3px 8px;white-space:normal;text-transform:none;letter-spacing:0;font-size:12px}
 .lbl{font-size:11px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted);margin-bottom:3px}
 .msg{padding:9px 14px;border-radius:6px;margin:12px 0;font-size:13.5px}.good{background:#e2f2e6;color:#1e6e46}.bad{background:#f1e4e4;color:#9c3a3a}
 code{font-size:11.5px}
</style></head><body>
<div class="topbar"><b>Bellhaven Account Review</b><span class="ro">The CRM changes only when you click Approve</span>
 <a href="{{url_for('queue')}}" class="{{'on' if view=='queue'}}">Review queue ({{counts.pending}})</a>
 <a href="{{url_for('history')}}" class="{{'on' if view=='history'}}">Decided ({{counts.decided}})</a>
 <a href="{{crm_url}}/accounts" target="_blank">Open CRM ↗</a>
 {% if run %}<span class="run">Last run {{run.finished_at|localtime}} · {{run.locations}} locations · {{run.accounts}} accounts</span>{% endif %}
</div>
<div class="wrap">
 <h1>{{'Review queue' if view=='queue' else 'Decided proposals'}}</h1>
 <div class="muted">{{rows|length}} {{'proposal' if rows|length==1 else 'proposals'}}{% if view=='queue' %} awaiting a decision · hover over a proposal to see its evidence{% endif %}</div>
 {% if msg %}<div class="msg {{'good' if ok else 'bad'}}">{{msg}}</div>{% endif %}
 <div class="searchrow">
  {% if view=='history' %}
  <a class="chip {{'on' if not st}}" href="?action={{cur or ''}}">All statuses ({{status_total}})</a>
  {% for s_, n in status_counts %}<a class="chip {{'on' if st==s_}}" href="?status={{s_}}&action={{cur or ''}}"><span class="status s-{{s_}}" style="padding:0 6px">{{s_|title}}</span> {{n}}</a>{% endfor %}
  <span style="flex-basis:100%;height:0"></span>
  {% endif %}
  <a class="chip {{'on' if not cur}}" href="?status={{st or ''}}">All ({{all_count}})</a>
  {% for a, n in action_counts %}<a class="chip {{'on' if cur==a}}" href="?status={{st or ''}}&action={{a}}">{{a|replace('_',' ')|title}} ({{n}})</a>{% endfor %}
  <input type="text" id="q" placeholder="Filter by name or id…" oninput="filt(this.value)" style="margin-left:auto">
 </div>
 {% if rows %}
 <div class="tablebox"><table>
  <tr><th>Action</th><th>Proposal</th><th>Account</th><th>Change</th><th title="Only medium and low are shown; blank means high confidence">Confidence</th>
   {% if view=='queue' %}<th>Decision</th>{% else %}<th>Status</th><th>Decided</th>{% endif %}</tr>
  {% for p in rows %}{% set d=p.payload %}
  <tr class="main" data-s="{{(p.title ~ ' ' ~ p.target ~ ' ' ~ p.account_name)|lower}}">
   <td><span class="status a-{{p.action}}">{{p.action|replace('_',' ')}}</span></td>
   <td class="t"><div class="ph">{{p.head}}</div><div class="pd">{{p.detail}}</div></td>
   <td class="acct">{% if p.target_is_account %}<a href="{{crm_url}}/accounts/{{p.target}}" target="_blank">{{p.account_name}}<span class="id">{{p.target}}</span></a>{% else %}<span class="muted">new account</span>{% endif %}</td>
   <td class="chg">{% for k, v in p.change %}<div><span class="k">{{k}}</span> → {{v}}</div>{% endfor %}</td>
   <td>{% if p.confidence != "high" %}<span class="status c-{{p.confidence}}">{{p.confidence}}</span>{% endif %}</td>
   {% if view=='queue' %}
   <td class="dec"><form class="act" method="post">
    <input type="hidden" name="action" value="{{cur or ''}}">
    <input type="hidden" name="comment" value="">
    <button class="ok" formaction="{{url_for('approve',key=p.key)}}" onclick="return confirm('Write this change to the CRM?')">Approve</button>
    <button class="no" formaction="{{url_for('reject',key=p.key)}}" onclick="return askReason(this)">Reject</button>
   </form></td>
   {% else %}
   <td><span class="status s-{{p.status}}">{{p.status}}</span>
    <form method="post" action="{{url_for('reopen',key=p.key)}}" style="display:inline;margin-left:6px">
     <input type="hidden" name="status" value="{{st or ''}}">
     {% if p.status=='approved' %}
     <button class="no" title="Reverse this change in the CRM and put it back in the review queue"
      onclick="return confirm('Undo this approval?\n\nThe CRM fields go back to their previous values. An account this approval created cannot be deleted (the API has no delete), so it will be marked Inactive with a note.\n\nThe proposal then goes back to the review queue.')">Undo</button>
     {% else %}
     <button class="no" title="Nothing was written to the CRM; put it back in the review queue">Back to queue</button>
     {% endif %}
    </form></td>
   <td class="muted">{{p.decided_at|localtime}}{% if p.decision_comment %} · “{{p.decision_comment}}”{% endif %}</td>
   {% endif %}
  </tr>
  <tr class="det" hidden><td colspan="{{6 if view=='queue' else 7}}">
   <div class="tiphead" hidden><h3>{{p.title}}</h3><div class="help">{{help.get(p.action,"")}} · confidence: <b>{{p.confidence}}</b>{% if p.status!="pending" %} · status: <b>{{p.status}}</b>{% endif %}</div></div>
   <div class="lbl">Why</div><ul>{% for r in d.reasons %}<li>{{r}}</li>{% endfor %}</ul>
   <div class="ev">
   {% for label, block in d.evidence.items() if block %}
    <div><div class="lbl">{{label|replace('_',' ')}}</div>
    {% if block is mapping %}<table>{% for k,v in block.items() %}<tr><th>{{k}}</th><td>{{v}}</td></tr>{% endfor %}</table>
    {% else %}<table>{% for b in block %}<tr><td>{{b.name}} — {{b.billing_street}}, {{b.billing_city}} {{b.billing_state}} ({{b.parent_name or 'no parent'}})</td></tr>{% endfor %}</table>{% endif %}
    </div>{% endfor %}
    <div><div class="lbl">Will write</div><table>{% for op in d.ops %}<tr><th>{{op.op}} {{op.account_id or 'new account'}}</th><td><code>{{op.fields|tojson}}</code></td></tr>{% endfor %}</table></div>
   </div>
   {% if p.result %}<div class="lbl" style="margin-top:10px">Result</div><code>{{p.result|tojson}}</code>{% endif %}
  </td></tr>
  {% endfor %}
 </table></div>
 {% else %}<p class="muted">Nothing here. Run <code>python run_pipeline.py</code> to generate proposals.</p>{% endif %}
</div>
<div id="tip"></div>
<script>
 var tip=document.getElementById('tip'), hideT=null;
 function hideSoon(){clearTimeout(hideT);hideT=setTimeout(function(){tip.style.display='none';},250);}
 function keep(){clearTimeout(hideT);}
 tip.addEventListener('mouseenter',keep);
 tip.addEventListener('mouseleave',hideSoon);
 window.addEventListener('scroll',function(){tip.style.display='none';});
 document.querySelectorAll('tr.main td.t').forEach(function(cell){
  var d=cell.parentElement.nextElementSibling;
  cell.addEventListener('mouseenter',function(){
   keep();
   tip.innerHTML=d.firstElementChild.innerHTML;
   var h=tip.querySelector('.tiphead');if(h)h.hidden=false;
   tip.style.display='block';tip.scrollTop=0;
   var b=cell.getBoundingClientRect(),w=tip.offsetWidth,ht=tip.offsetHeight;
   var x=b.right+8; if(x+w>innerWidth-8)x=Math.max(8,b.left-w-8);
   var y=b.top;     if(y+ht>innerHeight-8)y=Math.max(8,innerHeight-ht-8);
   tip.style.left=x+'px';tip.style.top=y+'px';
  });
  cell.addEventListener('mouseleave',hideSoon);
 });

 function askReason(b){var r=prompt('Why are you rejecting this? (optional, saved with the decision)','');
  if(r===null)return false; b.form.comment.value=r; return true;}
 function filt(q){q=q.toLowerCase();document.querySelectorAll('tr.main').forEach(function(r){
  var show=r.dataset.s.indexOf(q)>-1;r.style.display=show?'':'none';
});}
</script>
</body></html>
"""

ORDER = ["CHOW", "CHOW_LINK", "REPARENT", "DUPLICATE", "RENAME", "ADDRESS_FIX", "NEW_ACCOUNT", "NOT_ON_SITE"]


def _order(action):
    return ORDER.index(action) if action in ORDER else 99


FIELD_LABEL = {"parent_id": "parent", "duplicate_of_account": "duplicate of", "chow_current_account": "linked to",
               "name": "rename to", "billing_street": "street", "billing_zip": "zip", "status": "status"}


def _short(name):
    return (name or "").replace(" (Parent Account)", "")


def _id_names(rows):
    """account id -> name, from the evidence the matcher stored with each proposal."""
    names = {}
    for r in rows:
        ev = r["payload"].get("evidence", {})
        for block in ev.values():
            for acct in (block if isinstance(block, list) else [block]):
                if isinstance(acct, dict) and acct.get("account_id") and acct.get("name"):
                    names[acct["account_id"]] = acct["name"]
        for op in r["payload"].get("ops", []):
            pid = op.get("fields", {}).get("parent_id")
            if pid:  # the matcher only ever sets parent_id to the Bellhaven parent
                names[pid] = config.TARGET_PARENT_NAME
    return names


# Plain-English heading per action; the rest of the proposal title becomes the detail line.
HEADLINE = {
    "CHOW": ("Change of ownership", r"^Change of ownership: ", ""),
    "CHOW_LINK": ("Sold to another owner", r"^Change of ownership: ", ""),
    "REPARENT": ("Move under Bellhaven", r"^Move (.*) to Bellhaven$", r"\1"),
    "DUPLICATE": ("Duplicate record", r"^Mark (.*) as duplicate of (.*)$", r"\1 is a copy of \2"),
    "RENAME": ("Update name", r"^Rename ", ""),
    "ADDRESS_FIX": ("Fix address", r"^Fix address on ", ""),
    "NEW_ACCOUNT": ("New account", r"^Create account (.*) under Bellhaven$", r"\1"),
    "NOT_ON_SITE": ("No longer on website", r"^Flag (.*) for review - no longer on Bellhaven website$",
                    r"\1 – check whether it was sold, closed or renamed"),
}


def _headline(action, title):
    head, pattern, repl = HEADLINE.get(action, (action.replace("_", " ").title(), r"^$", ""))
    detail = re.sub(pattern, repl, title).replace(" -> ", " → ")
    return head, detail


def _change_summary(payload, names):
    """What will be written, as (label, value) pairs with account ids replaced by names."""
    parts = []
    for op in payload.get("ops", []):
        fields = {k: v for k, v in op.get("fields", {}).items() if k != "note"}
        if op["op"] == "create":
            parts.append(("create", f"'{fields.get('name', 'account')}' under {_short(names.get(fields.get('parent_id'), 'Bellhaven'))}"))
            continue
        for k, v in fields.items():
            if isinstance(v, str) and v.startswith("$"):
                v = "the new Bellhaven account"
            elif k in ("parent_id", "duplicate_of_account", "chow_current_account"):
                v = _short(names.get(v, v))
            parts.append((FIELD_LABEL.get(k, k), v))
    return parts


STATUS_ORDER = ["approved", "rejected", "failed", "stale"]


@app.template_filter("localtime")
def localtime(ts):
    """'2026-12-03 05:40:01Z' (stored in UTC) -> 'Dec 2, 10:40 PM' in this computer's time zone."""
    if not ts:
        return ""
    try:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone()
    except ValueError:
        return ts
    hour = t.hour % 12 or 12
    return f"{t:%b} {t.day}, {hour}:{t:%M} {'AM' if t.hour < 12 else 'PM'}"


def _render(view, rows, msg=None, ok=True):
    status_counts = Counter(r["status"] for r in rows)
    st = request.args.get("status") or None
    rows = [r for r in rows if not st or r["status"] == st]
    action_counts = Counter(r["action"] for r in rows)
    cur = request.args.get("action") or None
    rows = [r for r in rows if not cur or r["action"] == cur]
    rows.sort(key=lambda r: (_order(r["action"]), r["title"]))
    names = _id_names(store.list(("pending", "approved", "rejected", "failed", "stale")))
    for r in rows:
        r["change"] = _change_summary(r["payload"], names)
        r["short_title"] = _short(r["title"])
        r["head"], r["detail"] = _headline(r["action"], r["short_title"])
        r["account_name"] = names.get(r["target"], r["target"])
        r["target_is_account"] = r["action"] != "NEW_ACCOUNT"
    counts = {"pending": len(store.list(("pending",))),
              "decided": len(store.list(("approved", "rejected", "failed", "stale")))}
    return render_template_string(
        PAGE, rows=rows, view=view, help=ACTION_HELP, st=st, status_total=sum(status_counts.values()),
        status_counts=[(k, status_counts[k]) for k in STATUS_ORDER if status_counts[k]], msg=msg, ok=ok, counts=counts, run=store.last_run(), cur=cur,
        action_counts=sorted(action_counts.items(), key=lambda kv: _order(kv[0])),
        all_count=sum(action_counts.values()), crm_url=f"{config.BASE_URL}/crm/{config.TOKEN}")


@app.get("/")
def queue():
    return _render("queue", store.list(("pending",)), request.args.get("msg"), request.args.get("ok", "1") == "1")


@app.get("/history")
def history():
    return _render("history", store.list(("approved", "rejected", "failed", "stale")),
                   request.args.get("msg"), request.args.get("ok", "1") == "1")


@app.post("/p/<key>/approve")
def approve(key):
    p = store.get(key)
    if not p or p["status"] != "pending":
        return redirect(url_for("queue", action=request.form.get("action") or None, msg="Already decided.", ok=0))
    comment = request.form.get("comment", "")
    try:
        earlier = json.loads(p["result"]) if p.get("result") else {}
        result = apply_proposal(CRMClient(), p["payload"], reuse=earlier.get("retired_accounts"))
        store.decide(key, "approved", comment, result)
        reused = [op["account_id"] for op in result["applied"] if op.get("reused")]
        extra = f" (reactivated the account from the earlier, undone approval: {', '.join(reused)})" if reused else ""
        return redirect(url_for("queue", action=request.form.get("action") or None, msg=f"Written to CRM: {p['title']}{extra}"))
    except StaleProposal as e:
        store.decide(key, "stale", comment, {"error": str(e)})
        return redirect(url_for("queue", action=request.form.get("action") or None, msg=f"Not written - record changed since proposal: {e}", ok=0))
    except Exception as e:  # API error etc. - keep it visible, never silently drop
        store.decide(key, "failed", comment, {"error": str(e)})
        return redirect(url_for("queue", action=request.form.get("action") or None, msg=f"Write failed: {e}", ok=0))


@app.post("/p/<key>/reject")
def reject(key):
    p = store.get(key)
    if p and p["status"] == "pending":
        store.decide(key, "rejected", request.form.get("comment", ""))
    return redirect(url_for("queue", action=request.form.get("action") or None, msg=f"Rejected: {p['title'] if p else key}"))


@app.post("/p/<key>/reopen")
def reopen(key):
    """Move a decided proposal back to the review queue.
    Approved -> first undo the CRM write (see apply.undo_proposal). Otherwise nothing was written."""
    p = store.get(key)
    back = lambda msg, ok=1: redirect(url_for("history", status=request.form.get("status") or None, msg=msg, ok=ok))
    if not p or p["status"] == "pending":
        return back("Already in the review queue.", 0)
    if p["status"] != "approved":
        store.reopen(key)
        return redirect(url_for("queue", msg=f"Back in the queue: {p['title']}"))
    result = json.loads(p["result"]) if p.get("result") else None
    try:
        undone = undo_proposal(CRMClient(), p["payload"], result)
    except StaleProposal as e:
        return back(f"Not undone - {e}", 0)
    except Exception as e:  # API error etc.
        return back(f"Undo failed, nothing marked: {e}", 0)
    store.reopen(key, {"previously_approved": p["decided_at"], **undone})
    return redirect(url_for("queue", msg=f"Undone in the CRM and back in the queue: {p['title']}"))


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
