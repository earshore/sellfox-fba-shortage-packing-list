# -*- coding: utf-8 -*-
"""Build one packing-list PDF per shortage shipment from an audit JSON file.

Usage:
  python scripts/build_packing_lists.py --input output/5组_fba_shipments.json
  python scripts/build_packing_lists.py --input output/5组_fba_shipments.json \
      --out-dir output/5组_少收货件装箱单 --zip output/5组_少收货件装箱单_12票.zip

Default selection: status == CLOSED and quantityReceived < quantity (少收).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from packing_list_pdf import build_shortage_pdfs, shipment_shortage  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="Generate FBA shortage packing-list PDFs from audit JSON")
    ap.add_argument("--input", required=True, help="audit JSON from audit_fba_shipments.py (or a raw shipment list)")
    ap.add_argument("--label", default="", help="group label, e.g. 5组 (default: from audit JSON)")
    ap.add_argument("--out-dir", default="", help="PDF output directory")
    ap.add_argument("--zip", dest="zip_path", default="", help="zip file path (default: sibling of out-dir)")
    ap.add_argument("--no-zip", action="store_true", help="do not create a zip")
    ap.add_argument("--shipments", default="", help="comma separated amazonShipmentIds to restrict (optional)")
    ap.add_argument("--all-closed-negative", action="store_true", help="(default) CLOSED and received < declared")
    args = ap.parse_args()

    src = Path(args.input).expanduser().resolve()
    data = json.loads(src.read_text(encoding="utf-8"))
    if isinstance(data, list):
        label = args.label or src.stem
        rows = data
        end_str = date.today().isoformat()
    else:
        label = args.label or data.get("label") or src.stem
        rows = data.get("shipments") or []
        end_str = str((data.get("range") or {}).get("end") or date.today().isoformat())[:10]

    selected = [r for r in rows if shipment_shortage(r)]
    if args.shipments.strip():
        want = {x.strip() for x in args.shipments.split(",") if x.strip()}
        selected = [r for r in selected if r.get("amazonShipmentId") in want]
    selected.sort(key=lambda r: ((r.get("quantityReceived") or 0) - (r.get("quantity") or 0), r.get("shippedDate") or ""))

    if not selected:
        print(json.dumps({"label": label, "count": 0, "message": "no CLOSED shipment with quantityReceived < quantity"}, ensure_ascii=False))
        return 0

    out_dir = Path(args.out_dir).expanduser().resolve() if args.out_dir else src.parent / f"{label}_少收货件装箱单_{end_str}"
    zip_path = None
    if not args.no_zip:
        zip_path = Path(args.zip_path).expanduser().resolve() if args.zip_path else out_dir.parent / f"{label}_少收货件装箱单_{len(selected)}票_{end_str}.zip"

    manifest = build_shortage_pdfs(selected, label, out_dir, zip_path=zip_path,
                                   manifest_path=out_dir / "_manifest.json")
    print(json.dumps({
        "label": label, "count": manifest["count"], "qty": manifest["qty"], "diff": manifest["diff"],
        "out_dir": str(out_dir), "zip": str(zip_path) if zip_path else None,
        "shipments": [{"shipment": i["shipment"], "diff": i["diff"], "boxes": i["boxes"], "skus": i["skus"]} for i in manifest["items"]],
    }, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
