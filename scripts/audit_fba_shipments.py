# -*- coding: utf-8 -*-
"""Pull FBA (STA) shipment details from Sellfox OpenAPI and audit received vs declared quantities.

Output: one JSON file consumed by build_packing_lists.py

API facts (verified live):
  * /api/inbound/shipment/detailsPage.json
      body: createTimeStart, createTimeEnd ("yyyy-MM-dd HH:mm:ss"), pageNo (1-based),
            pageSize (<= 50), optional shopIdList
      The create-time window MUST be <= 30 days -> this script slices the range into
      <= 29-day windows and de-duplicates by amazonShipmentId.
  * Response data: {pageNo, pageSize, totalPage, totalSize, rows}

Definition of "shortage" (少收):
    status == "CLOSED"  and  quantityReceived < quantity
    diff = quantityReceived - quantity   (negative = short, positive = over)

Usage:
  python scripts/audit_fba_shipments.py --group 5 --start 2026-01-01 --end 2026-12-18 \
      --out output/5组_fba_shipments.json
  python scripts/audit_fba_shipments.py --shop-ids 10001,10002 --start 2026-01-01 --end 2026-12-18
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from sellfox_client import SellfoxClient, SellfoxError  # noqa: E402

DETAILS_PATH = "/api/inbound/shipment/detailsPage.json"
SHOP_LIST_PATH = "/api/shop/pageList.json"
MAX_WINDOW_DAYS = 29      # API hard limit is 30; keep one day of margin
PAGE_SIZE = 50            # API hard limit
CALL_ATTEMPTS = 3


def parse_day(s: str) -> date:
    s = str(s).strip()[:10]
    return datetime.strptime(s, "%Y-%m-%d").date()


def windows(start: date, end: date, max_days: int = MAX_WINDOW_DAYS):
    """Yield (start_str, end_str) covering [start, end] with each span <= max_days."""
    cur = start
    while cur <= end:
        stop = min(cur + timedelta(days=max_days - 1), end)
        yield f"{cur.isoformat()} 00:00:00", f"{stop.isoformat()} 23:59:59"
        cur = stop + timedelta(days=1)


def call_with_retry(client: SellfoxClient, path: str, body: dict) -> dict:
    last = None
    for i in range(CALL_ATTEMPTS):
        try:
            return client.call_ok(path, body)
        except SellfoxError as exc:
            last = exc
            if i < CALL_ATTEMPTS - 1:
                time.sleep(2 * (i + 1))
    raise last  # type: ignore[misc]


def resolve_group_shops(client: SellfoxClient, group: str) -> list[dict]:
    """Find shops whose name starts with '<group>-' via /api/shop/pageList.json."""
    shops: list[dict] = []
    page = 1
    while True:
        data = call_with_retry(client, SHOP_LIST_PATH, {"pageNo": page, "pageSize": 50})
        rows = data.get("rows") or []
        shops.extend(rows)
        total_page = int(data.get("totalPage") or 1)
        if page >= total_page or not rows:
            break
        page += 1
    pat = re.compile(rf"^{re.escape(group)}-")
    return [s for s in shops if pat.match(str(s.get("name") or ""))]


def fetch_shipments(
    client: SellfoxClient,
    start: date,
    end: date,
    shop_ids: list[int] | None = None,
    page_size: int = PAGE_SIZE,
    progress: bool = True,
) -> list[dict]:
    seen: dict[str, dict] = {}
    wins = list(windows(start, end))
    for wi, (ws, we) in enumerate(wins, 1):
        page = 1
        total = 0
        while True:
            body: dict = {
                "createTimeStart": ws,
                "createTimeEnd": we,
                "pageNo": page,
                "pageSize": min(page_size, PAGE_SIZE),
            }
            if shop_ids:
                body["shopIdList"] = shop_ids
            data = call_with_retry(client, DETAILS_PATH, body)
            rows = data.get("rows") or []
            total = int(data.get("totalSize") or 0)
            total_page = int(data.get("totalPage") or 1)
            for r in rows:
                sid = r.get("amazonShipmentId")
                if sid:
                    seen[sid] = r
            if progress:
                print(f"[window {wi}/{len(wins)}] {ws[:10]}~{we[:10]} page {page}/{total_page} rows={len(rows)} totalSize={total}",
                      file=sys.stderr, flush=True)
            if page >= total_page or not rows:
                break
            page += 1
    return list(seen.values())


def site_of(row: dict) -> str:
    name = str(row.get("shopName") or "")
    return name.rsplit("-", 1)[-1] if "-" in name else ""


def summarize(rows: list[dict]) -> dict:
    closed = [r for r in rows if r.get("status") == "CLOSED"]
    short = [r for r in closed if (r.get("quantityReceived") or 0) < (r.get("quantity") or 0)]
    over = [r for r in closed if (r.get("quantityReceived") or 0) > (r.get("quantity") or 0)]
    netzero = [
        r for r in closed
        if (r.get("quantityReceived") or 0) == (r.get("quantity") or 0)
        and any((x.get("quantityReceived") or 0) != (x.get("quantity") or 0) for x in (r.get("itemList") or []))
    ]
    sku_rows = 0
    for r in closed:
        for x in r.get("itemList") or []:
            if (x.get("quantityReceived") or 0) != (x.get("quantity") or 0):
                sku_rows += 1
    declared = sum(r.get("quantity") or 0 for r in closed)
    received = sum(r.get("quantityReceived") or 0 for r in closed)
    return {
        "total": len(rows),
        "byStatus": dict(Counter(str(r.get("status")) for r in rows)),
        "closedCount": len(closed),
        "closedDeclared": declared,
        "closedReceived": received,
        "closedNetDiff": received - declared,
        "shortCount": len(short),
        "shortSum": sum((r.get("quantityReceived") or 0) - (r.get("quantity") or 0) for r in short),
        "overCount": len(over),
        "overSum": sum((r.get("quantityReceived") or 0) - (r.get("quantity") or 0) for r in over),
        "netZeroSkuMixCount": len(netzero),
        "netZeroSkuMix": [r.get("amazonShipmentId") for r in netzero],
        "skuDiffRows": sku_rows,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="Pull FBA shipments from Sellfox and audit received vs declared quantity")
    ap.add_argument("--start", required=True, help="createTime start date, YYYY-MM-DD")
    ap.add_argument("--end", default=date.today().isoformat(), help="createTime end date, YYYY-MM-DD (default: today)")
    ap.add_argument("--group", default="", help="shop-name prefix group, e.g. 5 matches shops named '5-...'")
    ap.add_argument("--shop-ids", default="", help="comma separated Sellfox shop ids (alternative to --group)")
    ap.add_argument("--label", default="", help="output label, e.g. 5组")
    ap.add_argument("--out", default="", help="output audit JSON path")
    ap.add_argument("--quiet", action="store_true", help="suppress per-window progress on stderr")
    args = ap.parse_args()

    start, end = parse_day(args.start), parse_day(args.end)
    if start > end:
        raise SystemExit("--start must be <= --end")

    client = SellfoxClient()

    shops: list[dict] = []
    shop_ids: list[int] = []
    if args.group:
        shops = resolve_group_shops(client, args.group)
        shop_ids = [int(s["id"]) for s in shops if str(s.get("id", "")).isdigit()]
        if not shop_ids:
            print(json.dumps({"label": f"{args.group}组", "count": 0,
                              "message": f"no shop found whose name starts with '{args.group}-'"}, ensure_ascii=False))
            return 0
    elif args.shop_ids.strip():
        shop_ids = [int(x) for x in args.shop_ids.split(",") if x.strip()]
        if not shop_ids:
            raise SystemExit("--shop-ids is empty")

    label = args.label or (f"{args.group}组" if args.group else "全店")

    rows = fetch_shipments(client, start, end, shop_ids or None, progress=not args.quiet)
    if args.group:
        # defensive: never mix other groups' shops even if the API ignored the filter
        pat = re.compile(rf"^{re.escape(args.group)}-")
        rows = [r for r in rows if pat.match(str(r.get("shopName") or ""))]
    rows.sort(key=lambda r: (str(r.get("shippedDate") or "9999"), str(r.get("amazonShipmentId") or "")))

    stats = summarize(rows)
    out_path = Path(args.out).expanduser().resolve() if args.out else (
        Path.cwd() / "output" / f"{label}_fba_shipments_{end.isoformat()}.json"
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "label": label,
        "range": {"start": start.isoformat(), "end": end.isoformat()},
        "group": args.group or None,
        "shopIds": shop_ids,
        "shops": [{"id": s.get("id"), "name": s.get("name")} for s in shops] if shops else None,
        "stats": stats,
        "shipments": rows,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")

    shortage = sorted(
        [
            {
                "shipment": r.get("amazonShipmentId"),
                "shop": r.get("shopName"),
                "shippedDate": str(r.get("shippedDate") or "")[:10],
                "declared": r.get("quantity") or 0,
                "received": r.get("quantityReceived") or 0,
                "diff": (r.get("quantityReceived") or 0) - (r.get("quantity") or 0),
                "cartons": r.get("cartonNum") or 0,
            }
            for r in rows
            if r.get("status") == "CLOSED" and (r.get("quantityReceived") or 0) < (r.get("quantity") or 0)
        ],
        key=lambda x: (x["diff"], x["shippedDate"]),
    )
    print(json.dumps({
        "label": label,
        "out": str(out_path),
        "range": payload["range"],
        "shops": [s.get("name") for s in shops] if shops else None,
        "stats": stats,
        "shortages": shortage,
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
