# -*- coding: utf-8 -*-
"""Sellfox OpenAPI client (sign + token cache + 1 req/s rate limit).

Credentials are NEVER stored in this repository. Resolution order:
  1. Environment variables: SELLFOX_CLIENT_ID, SELLFOX_CLIENT_SECRET
     (optional: SELLFOX_PROXY, SELLFOX_BASE_URL, SELLFOX_TOKEN_FILE)
  2. JSON config file at ~/.sellfox_skill/config.json
     (override path with SELLFOX_CONFIG)

Example config:
  {"client_id": "...", "client_secret": "...", "proxy": "", "base_url": "https://openapi.sellfox.com"}

Sign rule:
  sign_str = "&".join(sorted([
      "access_token=<token>", "client_id=<id>", "method=post",
      "nonce=<nonce>", "timestamp=<ms>", "url=<path>"]))
  sign = HMAC-SHA256(client_secret, sign_str).hexdigest()
  Query string carries ONLY access_token, client_id, timestamp, nonce, sign.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
import re
import time
from pathlib import Path

import requests

DEFAULT_BASE = "https://openapi.sellfox.com"
DEFAULT_INTERVAL = 1.05  # seconds between requests (OpenAPI limit: 1 req/s)


class SellfoxError(RuntimeError):
    """Business or transport error returned by Sellfox OpenAPI."""


class SellfoxAuthError(SellfoxError):
    """Token could not be obtained (bad credentials / IP allowlist / network)."""


class SellfoxIPBlocked(SellfoxAuthError):
    def __init__(self, ip: str, request_id: str | None, raw: dict):
        self.ip = ip
        self.request_id = request_id
        self.raw = raw
        super().__init__(
            f"Sellfox rejected the egress IP {ip} (code=40005, requestId={request_id}). "
            f"Add this IP to the Sellfox OpenAPI allowlist, or set a fixed-IP proxy via "
            f"SELLFOX_PROXY / config.proxy."
        )


def _config_path() -> Path:
    p = os.environ.get("SELLFOX_CONFIG")
    return Path(p).expanduser() if p else Path.home() / ".sellfox_skill" / "config.json"


def load_config() -> dict:
    cfg: dict = {}
    cp = _config_path()
    if cp.is_file():
        try:
            cfg = json.loads(cp.read_text(encoding="utf-8"))
        except Exception as exc:
            raise SellfoxError(f"Cannot parse config {cp}: {exc}") from exc
    env_map = {
        "client_id": "SELLFOX_CLIENT_ID",
        "client_secret": "SELLFOX_CLIENT_SECRET",
        "proxy": "SELLFOX_PROXY",
        "base_url": "SELLFOX_BASE_URL",
        "token_file": "SELLFOX_TOKEN_FILE",
        "min_interval": "SELLFOX_MIN_INTERVAL",
    }
    for key, env in env_map.items():
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    if not cfg.get("client_id") or not cfg.get("client_secret"):
        raise SellfoxError(
            "Missing Sellfox credentials. Set SELLFOX_CLIENT_ID / SELLFOX_CLIENT_SECRET, "
            f"or create {Path.home() / '.sellfox_skill' / 'config.json'} "
            '(see config.example.json). Never commit credentials.'
        )
    return cfg


class SellfoxClient:
    def __init__(self, config: dict | None = None):
        cfg = dict(config or load_config())
        self.client_id = str(cfg["client_id"])
        self.client_secret = str(cfg["client_secret"])
        self.base = str(cfg.get("base_url") or DEFAULT_BASE).rstrip("/")
        self.proxy = str(cfg.get("proxy") or "").strip()
        self.min_interval = float(cfg.get("min_interval") or DEFAULT_INTERVAL)
        tp = cfg.get("token_file") or str(Path.home() / ".sellfox_skill" / "token.json")
        self.token_file = Path(tp).expanduser()
        self._last_call = 0.0
        self.session = requests.Session()
        if self.proxy:
            self.session.trust_env = False
            self.session.proxies = {"http": self.proxy, "https": self.proxy}
        self.token = self._load_token()
        if not self.token:
            self.token = self._fetch_token()

    # ---------- token ----------
    def _load_token(self) -> str | None:
        try:
            d = json.loads(self.token_file.read_text(encoding="utf-8"))
            if (
                str(d.get("client_id")) == self.client_id
                and time.time() * 1000 < float(d["expires_at_ms"]) - 3600_000
            ):
                return str(d["access_token"])
        except Exception:
            pass
        return None

    def _fetch_token(self, attempts: int = 2) -> str:
        last_err: Exception | None = None
        for i in range(attempts):
            try:
                r = self.session.get(
                    f"{self.base}/api/oauth/v2/token.json",
                    params={
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                        "grant_type": "client_credentials",
                    },
                    timeout=30,
                )
                j = r.json()
            except Exception as exc:  # transport or non-JSON
                last_err = SellfoxAuthError(f"token request failed: {exc}")
                if i < attempts - 1:
                    time.sleep(2)
                continue

            data = j.get("data") or {}
            if j.get("code") == 0 and data.get("access_token"):
                tok = str(data["access_token"])
                exp_ms = int(data.get("expires_in", 86_400_000))  # docs: ms
                self.token_file.parent.mkdir(parents=True, exist_ok=True)
                self.token_file.write_text(
                    json.dumps(
                        {
                            "access_token": tok,
                            "expires_at_ms": time.time() * 1000 + exp_ms,
                            "obtained_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                            "client_id": self.client_id,
                        },
                        ensure_ascii=False,
                    ),
                    encoding="utf-8",
                )
                return tok

            msg = str(j.get("msg") or "")
            if j.get("code") == 40005:
                m = re.search(r"([0-9]{1,3}(?:\.[0-9]{1,3}){3})", msg)
                ip = m.group(1) if m else "unknown"
                last_err = SellfoxIPBlocked(ip, j.get("requestId"), j)
                if i < attempts - 1:
                    time.sleep(3)
                continue

            last_err = SellfoxAuthError(
                f"token failed: code={j.get('code')} msg={msg} requestId={j.get('requestId')}"
            )
            if i < attempts - 1:
                time.sleep(2)
        raise last_err or SellfoxAuthError("token unavailable")

    # ---------- signing & call ----------
    def _sign(self, token: str, nonce: str, ts: str, path: str) -> str:
        sign_str = "&".join(
            sorted(
                [
                    f"access_token={token}",
                    f"client_id={self.client_id}",
                    "method=post",
                    f"nonce={nonce}",
                    f"timestamp={ts}",
                    f"url={path}",
                ]
            )
        )
        return hmac.new(
            self.client_secret.encode(), sign_str.encode(), hashlib.sha256
        ).hexdigest()

    def call(self, path: str, body: dict | None = None, _retry_token: bool = True) -> dict:
        gap = time.time() - self._last_call
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        nonce = str(random.randint(1, 99999))
        ts = str(int(time.time() * 1000))
        qs = {
            "access_token": self.token,
            "client_id": self.client_id,
            "timestamp": ts,
            "nonce": nonce,
            "sign": self._sign(self.token, nonce, ts, path),
        }
        try:
            r = self.session.post(
                self.base + path,
                params=qs,
                json=body or {},
                headers={"Content-Type": "application/json"},
                timeout=90,
            )
        except requests.RequestException as exc:
            self._last_call = time.time()
            raise SellfoxError(f"transport error on {path}: {exc}") from exc
        self._last_call = time.time()
        try:
            payload = r.json()
        except Exception as exc:
            raise SellfoxError(f"HTTP {r.status_code} non-JSON from {path}: {r.text[:200]}") from exc

        if _retry_token and isinstance(payload, dict) and payload.get("code") == 40001:
            self.token = self._fetch_token()
            return self.call(path, body, _retry_token=False)
        return payload

    def call_ok(self, path: str, body: dict | None = None) -> dict:
        """Call and require code == 0; return the `data` object."""
        j = self.call(path, body)
        if j.get("code") != 0:
            raise SellfoxError(
                f"{path} failed: code={j.get('code')} msg={j.get('msg')} "
                f"requestId={j.get('requestId')}"
            )
        return j.get("data") or {}
