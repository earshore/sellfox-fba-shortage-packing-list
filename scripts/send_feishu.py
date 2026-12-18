# -*- coding: utf-8 -*-
"""Send files and/or a markdown summary to a Feishu (Lark) group chat via lark-cli, then read back.

Requires the `lark-cli` command (already logged in with bot identity).
NOTHING is hardcoded: chat id comes from --chat-id or env FEISHU_CHAT_ID.

lark-cli facts (learned the hard way):
  * --file / --markdown @path accept ONLY cwd-relative paths; absolute paths and ".." are rejected
    -> this script chdirs to the common ancestor directory of all inputs and passes "./rel" paths.
  * output is JSON; success is a dict with ok == true, data.message_id, data.chat_id, identity == "bot".
  * --idempotency-key max 50 chars; retrying with the same key prevents duplicate sends.
  * read back with: lark-cli im +messages-mget --as bot --message-ids id1,id2

Usage:
  python scripts/send_feishu.py --chat-id oc_xxx \
      --file output/5组_少收货件装箱单_12票_2026-12-18.zip \
      --markdown work/note.md --receipt work/receipt.json --expect "FBA15XXXXXX,5组"
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path


def find_lark_cli() -> str:
    cli = os.environ.get("LARK_CLI") or shutil.which("lark-cli")
    if not cli:
        raise SystemExit(
            "lark-cli not found. Install/enable the Feishu connector so that `lark-cli` is on PATH, "
            "or set LARK_CLI=/path/to/lark-cli."
        )
    return cli


def common_root(paths: list[Path]) -> Path:
    """Deepest directory that is an ancestor of every path (so no relative path needs '..')."""
    parts = [p.resolve().parent.parts for p in paths]
    common = []
    for seg in zip(*parts):
        if len(set(seg)) == 1:
            common.append(seg[0])
        else:
            break
    root = Path(*common) if common else Path(paths[0].resolve().anchor)
    return root


def rel_for_cli(path: Path, root: Path) -> str:
    rel = os.path.relpath(str(path.resolve()), str(root)).replace("\\", "/")
    if rel.startswith(".."):
        raise SystemExit(f"{path} is outside the common root {root}")
    return "./" + rel


def parse_ok(output: str, expect_chat: str) -> tuple[str | None, str | None]:
    """Extract message_id from lark-cli JSON; verify chat id and bot identity."""
    idx = output.find("{")
    last_err = "no JSON in output"
    while idx >= 0:
        try:
            obj, _ = json.JSONDecoder().raw_decode(output[idx:])
        except Exception:
            idx = output.find("{", idx + 1)
            continue
        if isinstance(obj, dict):
            if obj.get("ok") is True:
                data = obj.get("data") or {}
                mid = data.get("message_id")
                chat = data.get("chat_id")
                ident = obj.get("identity")
                if not mid:
                    last_err = "ok=true but data.message_id missing"
                elif chat != expect_chat:
                    last_err = f"sent to unexpected chat_id={chat} (expected {expect_chat})"
                elif ident is not None and ident != "bot":
                    last_err = f"unexpected identity={ident}"
                else:
                    return mid, None
            else:
                last_err = f"ok!=true: {json.dumps(obj, ensure_ascii=False)[:300]}"
        idx = output.find("{", idx + 1)
    return None, last_err + " | tail: " + output[-400:]


def run(cli: str, args: list[str], cwd: str) -> tuple[int, str]:
    p = subprocess.run([cli] + args, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def idem_key(prefix: str, chat_id: str, item: str) -> str:
    h = hashlib.sha1(f"{chat_id}|{item}|{time.strftime('%Y%m%d')}".encode()).hexdigest()[:10]
    return f"{prefix}-{h}"[:50]


def send_one(cli: str, cwd: str, chat_id: str, args: list[str], key: str) -> tuple[str | None, str | None]:
    last_err = None
    for attempt in range(2):
        rc, out = run(cli, args + ["--chat-id", chat_id, "--as", "bot", "--idempotency-key", key], cwd)
        mid, err = parse_ok(out, chat_id)
        if mid:
            return mid, None
        last_err = f"rc={rc} {err}"
        time.sleep(1.5)
    return None, last_err


def main() -> int:
    ap = argparse.ArgumentParser(description="Send files / markdown to a Feishu group and verify via readback")
    ap.add_argument("--chat-id", default=os.environ.get("FEISHU_CHAT_ID", ""),
                    help="target Feishu chat id (oc_xxx); default env FEISHU_CHAT_ID")
    ap.add_argument("--file", action="append", default=[], help="file to send (repeatable)")
    ap.add_argument("--markdown", default="", help="markdown file path (sent last as a post message)")
    ap.add_argument("--text", default="", help="literal text message (sent last if --markdown is absent)")
    ap.add_argument("--key-prefix", default="fba-packing", help="idempotency key prefix (<= 20 chars recommended)")
    ap.add_argument("--receipt", default="", help="write send receipt JSON here")
    ap.add_argument("--expect", default="", help="comma separated tokens that must appear in readback")
    ap.add_argument("--no-verify", action="store_true", help="skip messages-mget readback")
    ap.add_argument("--dry-run", action="store_true", help="print planned lark-cli calls and exit")
    args = ap.parse_args()

    if not args.chat_id.strip():
        raise SystemExit("Missing chat id: pass --chat-id oc_xxx or set FEISHU_CHAT_ID.")
    chat_id = args.chat_id.strip()

    files = [Path(f).expanduser().resolve() for f in args.file]
    md = Path(args.markdown).expanduser().resolve() if args.markdown else None
    for p in files + ([md] if md else []):
        if not p.is_file():
            raise SystemExit(f"File not found: {p}")
    if not files and not md and not args.text:
        raise SystemExit("Nothing to send: provide --file, --markdown or --text.")
    if args.markdown and args.text:
        raise SystemExit("Provide either --markdown or --text, not both.")

    all_paths = files + ([md] if md else [])
    root = common_root(all_paths) if all_paths else Path.cwd()
    cli = find_lark_cli()

    planned: list[dict] = []
    for f in files:
        rel = rel_for_cli(f, root)
        planned.append({
            "kind": "file", "path": str(f), "rel": rel,
            "args": ["im", "+messages-send", "--file", rel],
            "key": idem_key(args.key_prefix, chat_id, rel),
        })
    if md:
        rel = rel_for_cli(md, root)
        planned.append({
            "kind": "markdown", "path": str(md), "rel": rel,
            "args": ["im", "+messages-send", "--markdown", "@" + rel],
            "key": idem_key(args.key_prefix + "-md", chat_id, rel),
        })
    elif args.text:
        planned.append({
            "kind": "text", "path": None, "rel": None,
            "args": ["im", "+messages-send", "--text", args.text],
            "key": idem_key(args.key_prefix + "-txt", chat_id, args.text[:40]),
        })

    if args.dry_run:
        print(json.dumps({"chat_id": chat_id, "cwd": str(root), "calls": planned}, ensure_ascii=False, indent=1))
        return 0

    sent: list[dict] = []
    for item in planned:
        mid, err = send_one(cli, str(root), chat_id, item["args"], item["key"])
        if not mid:
            raise SystemExit(f"FAIL send {item['kind']} {item['rel'] or ''}: {err}")
        printed = {"kind": item["kind"], "file": item["rel"], "message_id": mid, "path": item["path"]}
        sent.append(printed)
        print(f"sent {item['kind']} {item['rel'] or ''} -> {mid}", flush=True)

    readback_ok = None
    if not args.no_verify:
        ids = [s["message_id"] for s in sent]
        rc, out = run(cli, ["im", "+messages-mget", "--as", "bot", "--message-ids", ",".join(ids)], str(root))
        missing = [i for i in ids if i not in out]
        missing_tokens = [t for t in (x.strip() for x in args.expect.split(",")) if t and t not in out]
        if rc != 0 or missing or chat_id not in out or missing_tokens:
            raise SystemExit(
                f"FAIL readback rc={rc} missing_ids={missing} missing_tokens={missing_tokens}: {out[-800:]}"
            )
        readback_ok = True
        print(f"readback ok: {len(ids)} message(s) verified in {chat_id}", flush=True)

    receipt = {
        "chat_id": chat_id,
        "sent_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "items": sent,
        "readback_ok": readback_ok,
    }
    if args.receipt:
        rp = Path(args.receipt).expanduser().resolve()
        rp.parent.mkdir(parents=True, exist_ok=True)
        rp.write_text(json.dumps(receipt, ensure_ascii=False, indent=1), encoding="utf-8")
    print(json.dumps({"status": "success", "chat_id": chat_id, "sent": len(sent),
                      "readback_ok": readback_ok}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
