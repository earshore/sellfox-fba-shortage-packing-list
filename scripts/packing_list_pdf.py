# -*- coding: utf-8 -*-
"""Generate ERP-style FBA packing list PDFs (one PDF per shipment) from STA shipment details.

Input rows are Sellfox `/api/inbound/shipment/detailsPage.json` shipment objects.
Layout matches the Sellfox ERP "FBA货件-装箱信息-导出装箱单" template:
  header info -> MSKU/ASIN/FNSKU/商品装箱量/第1..N箱 -> totals -> per-box weight/dimensions.
"""
from __future__ import annotations

import os
import re
import zipfile
from collections import OrderedDict
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

_FONT_CACHE: tuple[str, str] | None = None

# (regular, bold, subfont_idx); first existing path wins
_FONT_CANDIDATES = [
    (os.environ.get("SKILL_CJK_FONT", ""), os.environ.get("SKILL_CJK_FONT_BOLD", ""), 0),
    (r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\msyhbd.ttc", 0),
    (r"C:\Windows\Fonts\simhei.ttf", r"C:\Windows\Fonts\simhei.ttf", 0),
    ("/System/Library/Fonts/PingFang.ttc", "/System/Library/Fonts/PingFang.ttc", 0),
    ("/System/Library/Fonts/STHeiti Medium.ttc", "/System/Library/Fonts/STHeiti Medium.ttc", 0),
    ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", 0),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
     "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", 0),
]


def _fonts() -> tuple[str, str]:
    global _FONT_CACHE
    if _FONT_CACHE:
        return _FONT_CACHE
    for reg, bold, idx in _FONT_CANDIDATES:
        if reg and Path(reg).is_file():
            bold = bold if bold and Path(bold).is_file() else reg
            try:
                pdfmetrics.registerFont(TTFont("SfPdfCJK", reg, subfontIndex=idx))
                pdfmetrics.registerFont(TTFont("SfPdfCJKBold", bold, subfontIndex=idx))
                _FONT_CACHE = ("SfPdfCJK", "SfPdfCJKBold")
                return _FONT_CACHE
            except Exception:
                continue
    raise RuntimeError(
        "No CJK font found for PDF. Install a CJK font (e.g. Microsoft YaHei / WenQuanYi) "
        "or set SKILL_CJK_FONT (and optionally SKILL_CJK_FONT_BOLD) to a .ttf/.ttc path."
    )


def fmt_num(v, nd: int = 2) -> str:
    if v is None:
        return ""
    f = float(v)
    s = f"{f:.{nd}f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def addr_of(row: dict) -> str:
    d = (row.get("shipmentDestination") or {}).get("destination") or {}
    parts = [
        d.get("countryCode"), d.get("stateOrProvinceCode"), d.get("city"),
        d.get("addressLine1"), d.get("addressLine2") or "", d.get("postalCode"),
    ]
    return ", ".join([str(x) if x is not None else "" for x in parts])


def manufacturer_of(row: dict) -> str:
    src = row.get("source") or {}
    return str(src.get("companyName") or src.get("name") or "")


def safe_filename(s: str) -> str:
    return re.sub(r'[\\/:*?"<>|\s]+', "_", str(s)).strip("._") or "group"


def shipment_shortage(row: dict) -> bool:
    return row.get("status") == "CLOSED" and (row.get("quantityReceived") or 0) < (row.get("quantity") or 0)


def validate_packing_data(row: dict):
    """Validate carton item data; returns (boxes, skus, box_totals, total_qty).

    Key gotcha: carton item uses lowercase `fnsku`; shipment itemList uses `fnSku`.
    """
    sid = row.get("amazonShipmentId") or "?"
    boxes = row.get("inboundCartonVos") or []
    if not boxes:
        raise ValueError(f"{sid}: no inboundCartonVos (装箱信息为空)")
    skus: OrderedDict = OrderedDict()
    box_totals = [0] * len(boxes)
    for bi, b in enumerate(boxes):
        items = b.get("itemList") or []
        if not items:
            raise ValueError(f"{sid}: box {bi + 1} has no items")
        by_msku = {}
        for it in items:
            msku = it.get("msku") or ""
            asin = it.get("asin") or ""
            fnsku = it.get("fnsku") or it.get("fnSku") or ""
            if not (msku and asin and fnsku):
                raise ValueError(f"{sid}: box {bi + 1} item missing msku/asin/fnsku: {it}")
            q = it.get("boxQuantity")
            if q is None:
                q = it.get("quantity") or 0
            if not q or q <= 0:
                raise ValueError(f"{sid}: box {bi + 1} item {msku} quantity <= 0")
            if msku in by_msku:
                raise ValueError(f"{sid}: box {bi + 1} duplicate MSKU {msku}")
            by_msku[msku] = q
            rec = skus.setdefault((msku, asin, fnsku), {"total": 0, "boxes": {}})
            rec["total"] += q
            rec["boxes"][bi] = rec["boxes"].get(bi, 0) + q
            box_totals[bi] += q
    total_qty = sum(box_totals)
    if total_qty != (row.get("quantity") or 0):
        raise ValueError(f"{sid}: carton qty {total_qty} != header quantity {row.get('quantity')}")
    if len(boxes) != (row.get("cartonNum") or len(boxes)):
        raise ValueError(f"{sid}: carton count {len(boxes)} != cartonNum {row.get('cartonNum')}")
    for bi, b in enumerate(boxes):
        for k in ("length", "width", "height", "weight"):
            if b.get(k) in (None, 0):
                raise ValueError(f"{sid}: box {bi + 1} missing {k}")
    return boxes, skus, box_totals, total_qty


def generate_packing_list_pdf(row: dict, label: str, out_dir: str | os.PathLike) -> dict:
    """Render one single-page packing list PDF for a shipment row."""
    FONT, FONT_B = _fonts()
    sid = row.get("amazonShipmentId") or "UNKNOWN"
    boxes, skus, box_totals, total_qty = validate_packing_data(row)
    n, ns = len(boxes), len(skus)
    is_land = n > 4
    page_w, page_h = landscape(A4) if is_land else A4
    margin = 16 if is_land else 24
    avail_w, avail_h = page_w - 2 * margin, page_h - 2 * margin

    if is_land:
        w_msku, w_asin, w_fnsku, w_qty = 196, 66, 68, 52
        info_h, head_h, total_h, bottom_h = 17, 19, 17, 17
        body_fs = 7.2 if n >= 10 else 8.2
        head_fs = 7.4 if n >= 10 else 8.4
        info_fs = 8.4
        box_w = min(46.0, (avail_w - w_msku - w_asin - w_fnsku - w_qty) / n)
        sku_h = min(19.0, (avail_h - info_h * 7 - head_h - total_h - bottom_h * 4) / ns)
        if box_w < 26:
            raise ValueError(f"{sid}: too many boxes ({n}) to fit one page")
        if sku_h < 11.5:
            raise ValueError(f"{sid}: too many SKUs ({ns}) to fit one page")
    else:
        w_msku, w_asin, w_fnsku, w_qty = 164, 68, 72, 52
        info_h, head_h, total_h, bottom_h = 21, 22, 21, 21
        body_fs = head_fs = info_fs = 9.2
        box_w = 46.0
        sku_h = min(22.0, (avail_h - info_h * 7 - head_h - total_h - bottom_h * 4) / ns)
        if sku_h < 15:
            raise ValueError(f"{sid}: too many SKUs ({ns}) to fit one page")

    col_w = [w_msku, w_asin, w_fnsku, w_qty] + [box_w] * n
    table_w = sum(col_w)
    if table_w > avail_w + 0.5:
        raise ValueError(f"{sid}: table width {table_w:.1f} exceeds page width {avail_w:.1f}")

    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(str(out_dir), f"{safe_filename(label)}_装箱单_{sid}.pdf")
    c = canvas.Canvas(out, pagesize=(page_w, page_h))
    c.setTitle(f"{sid} 装箱单")
    c.setAuthor(str(label))
    x0, y = margin, page_h - margin
    grid = colors.HexColor("#404040")
    grey = colors.HexColor("#D9D9D9")
    lw = 0.55

    def cell(x, ytop, w, h, text, font=FONT, fs=9, align="left", fill=None, span=1, pad=4):
        if fill is not None:
            c.setFillColor(fill)
            c.rect(x, ytop - h, w * span, h, stroke=0, fill=1)
        if text not in (None, ""):
            c.setFillColor(colors.black)
            avail_tw = w * span - 2 * pad
            tw = pdfmetrics.stringWidth(str(text), font, fs)
            if tw > avail_tw > 0:
                fs = max(5.2, fs * avail_tw / tw)
            c.setFont(font, fs)
            ty = ytop - h / 2 - fs * 0.34
            if align == "right":
                c.drawRightString(x + w * span - pad, ty, str(text))
            elif align == "center":
                c.drawCentredString(x + w * span / 2, ty, str(text))
            else:
                c.drawString(x + pad, ty, str(text))

    def hline(ytop, x, w):
        c.setStrokeColor(grid); c.setLineWidth(lw); c.line(x, ytop, x + w, ytop)

    def vline(x, ytop, h):
        c.setStrokeColor(grid); c.setLineWidth(lw); c.line(x, ytop, x, ytop - h)

    def box(x, ytop, w, h):
        c.setStrokeColor(grid); c.setLineWidth(lw); c.rect(x, ytop - h, w, h, stroke=1, fill=0)

    info = [
        ("货件编号", sid),
        ("货件名称", row.get("name") or ""),
        ("配送地址", addr_of(row)),
        ("箱子数量", str(n)),
        ("SKU 数量", str(ns)),
        ("商品数量", str(total_qty)),
        ("制造商", manufacturer_of(row)),
    ]
    ytop = y
    for lab, val in info:
        hline(ytop, x0, table_w)
        cell(x0, ytop, w_msku, info_h, lab, font=FONT, fs=info_fs, align="left", fill=colors.white, pad=5)
        cell(x0 + w_msku, ytop, table_w - w_msku, info_h, val, font=FONT, fs=info_fs, align="left", fill=colors.white, pad=5)
        vline(x0, ytop, info_h); vline(x0 + w_msku, ytop, info_h); vline(x0 + table_w, ytop, info_h)
        ytop -= info_h
    hline(ytop, x0, table_w)

    heads = ["MSKU", "ASIN", "FNSKU", "商品装箱量"] + [f"第{i + 1}箱" for i in range(n)]
    xx = x0
    for j, h in enumerate(heads):
        cell(xx, ytop, col_w[j], head_h, h, font=FONT_B, fs=head_fs,
             align=("left" if j == 0 else ("right" if j == 3 else "center")),
             fill=colors.white, pad=(4 if j in (0, 3) else 2))
        box(xx, ytop, col_w[j], head_h); xx += col_w[j]
    ytop -= head_h

    for (msku, asin, fnsku), rec in skus.items():
        xx = x0
        vals = [msku, asin, fnsku, rec["total"]] + [rec["boxes"].get(i, "") for i in range(n)]
        for j, v in enumerate(vals):
            align = "left" if j == 0 else ("right" if j >= 3 else "center")
            cell(xx, ytop, col_w[j], sku_h, v, font=FONT, fs=body_fs, align=align,
                 fill=colors.white, pad=(4 if j == 0 else 3))
            box(xx, ytop, col_w[j], sku_h); xx += col_w[j]
        ytop -= sku_h

    total_vals = ["", "", "", total_qty] + box_totals
    xx = x0
    for j, v in enumerate(total_vals):
        cell(xx, ytop, col_w[j], total_h, v, font=FONT_B, fs=body_fs,
             align=("right" if j >= 3 else "center"), fill=grey, pad=(4 if j == 3 else 3))
        box(xx, ytop, col_w[j], total_h); xx += col_w[j]
    ytop -= total_h

    specs = [
        ("包装箱重量（kg）：", [fmt_num(b.get("weight"), 2) for b in boxes]),
        ("包装箱长度（cm）：", [fmt_num(b.get("length"), 1) for b in boxes]),
        ("包装箱宽度（cm）：", [fmt_num(b.get("width"), 1) for b in boxes]),
        ("包装箱高度（cm）：", [fmt_num(b.get("height"), 1) for b in boxes]),
    ]
    left_w = sum(col_w[:4])
    for lab, vals in specs:
        cell(x0, ytop, left_w, bottom_h, lab, font=FONT, fs=info_fs, align="right", fill=colors.white, pad=8)
        box(x0, ytop, left_w, bottom_h)
        xx = x0 + left_w
        for i in range(n):
            cell(xx, ytop, box_w, bottom_h, vals[i], font=FONT, fs=body_fs, align="right", fill=colors.white, pad=4)
            box(xx, ytop, box_w, bottom_h); xx += box_w
        ytop -= bottom_h

    c.showPage(); c.save()
    return {
        "shipment": sid, "pdf": out, "boxes": n, "skus": ns, "qty": total_qty,
        "qty_received": row.get("quantityReceived"),
        "diff": (row.get("quantityReceived") or 0) - (row.get("quantity") or 0),
        "shippedDate": (row.get("shippedDate") or "")[:10],
        "shop": row.get("shopName"), "fc": (row.get("shipmentDestination") or {}).get("fulfillmentCenterId"),
        "landscape": is_land,
    }


def verify_pdf(path: str, row: dict) -> None:
    """Validate single page + presence of all MSKUs/FNSKUs/totals."""
    from pypdf import PdfReader  # requirement: pypdf

    rd = PdfReader(path)
    if len(rd.pages) != 1:
        raise ValueError(f"{row.get('amazonShipmentId')}: PDF has {len(rd.pages)} pages (expected 1)")
    text = rd.pages[0].extract_text() or ""
    sid = row.get("amazonShipmentId") or ""
    if sid not in text:
        raise ValueError(f"{sid}: shipment id missing in PDF")
    ms = (row.get("inboundCartonVos") or [])
    mskus = {it.get("msku") for b in ms for it in (b.get("itemList") or [])}
    fnskus = {it.get("fnsku") or it.get("fnSku") for b in ms for it in (b.get("itemList") or [])}
    if not all(s and s in text for s in mskus):
        raise ValueError(f"{sid}: MSKU missing in PDF")
    if not all(s and s in text for s in fnskus):
        raise ValueError(f"{sid}: FNSKU missing in PDF (check fnsku vs fnSku field)")
    n = len(ms)
    if f"第{n}箱" not in text or f"第{n + 1}箱" in text:
        raise ValueError(f"{sid}: box header count mismatch in PDF")
    if str(row.get("quantity")) not in text:
        raise ValueError(f"{sid}: total qty missing in PDF")


def build_shortage_pdfs(
    rows: list[dict],
    label: str,
    out_dir: str | os.PathLike,
    zip_path: str | os.PathLike | None = None,
    manifest_path: str | os.PathLike | None = None,
) -> dict:
    """Generate one PDF per row (shortage rows expected), optionally zip them."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("*.pdf"):
        old.unlink()
    items = []
    for r in rows:
        m = generate_packing_list_pdf(r, label, out_dir)
        verify_pdf(m["pdf"], r)
        items.append(m)
    manifest = {
        "label": label, "count": len(items),
        "qty": sum(i["qty"] for i in items),
        "diff": sum(i["diff"] for i in items),
        "zip": str(zip_path) if zip_path else None,
        "items": items,
    }
    mp = Path(manifest_path) if manifest_path else out_dir / "_manifest.json"
    import json
    mp.write_text(json.dumps(manifest, ensure_ascii=False, indent=1), encoding="utf-8")
    if zip_path:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for i in items:
                zf.write(i["pdf"], arcname=os.path.basename(i["pdf"]))
    return manifest
