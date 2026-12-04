"""Daily job: scrape website -> read CRM -> match -> queue proposals for review.

Never writes to the CRM. Writes happen only when a reviewer approves in the app.

    python run_pipeline.py            # normal run
    python run_pipeline.py --dry-run  # print proposals, don't touch the state DB
"""
import argparse
import json
import sys
from collections import Counter

from bellhaven import config
from bellhaven.crm import CRMClient
from bellhaven.matcher import Matcher
from bellhaven.scraper import scrape
from bellhaven.store import Store, now


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    started = now()
    locations = [loc.to_dict() for loc in scrape()]
    crm = CRMClient()
    accounts, contacts = crm.list_accounts(), crm.list_contacts()
    proposals, matches = Matcher(locations, accounts, contacts).run()

    counts = Counter(p["action"] for p in proposals)
    print(f"Scraped {len(locations)} locations ({sum(l['found_on'] == 'homepage' for l in locations)} homepage-only); "
          f"read {len(accounts)} CRM accounts, {len(contacts)} contacts")
    print(f"Confident matches needing no change: {len(matches)}")
    print("Proposals: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))

    if args.dry_run:
        for p in proposals:
            print(f"  [{p['action']:<11}] {p['title']}")
        return 0

    store = Store(config.DB_PATH)
    result = store.sync(proposals)
    store.log_run(started_at=started, finished_at=now(), locations=len(locations), accounts=len(accounts),
                  new_proposals=result["new"], skipped_decided=result["skipped_decided"],
                  summary=json.dumps({"by_action": counts, "matches": len(matches), **result}))
    print(f"Queued {result['new']} new; {result['skipped_decided']} already decided (not re-proposed); "
          f"{result['stale']} pending marked stale. Review at http://127.0.0.1:5000")
    return 0


if __name__ == "__main__":
    sys.exit(main())
