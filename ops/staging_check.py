"""Monitor eksternal + smoke/e2e staging (ARCHITECTURE.md §9). Hanya stdlib, dijalankan di GitHub Actions.

    python ops/staging_check.py --mode monitor   # kesehatan: /status (DB, cost-gateway, worker, bot), webhook
    python ops/staging_check.py --mode full      # + keamanan route publik & verifikasi webhook Meta

Env:
    STAGING_API_URL, STAGING_WEBHOOK_URL   (default: domain Railway staging)
    META_VERIFY_TOKEN                      (opsional; untuk uji verifikasi webhook di mode full)
    TG_BOT_TOKEN, TG_CHAT_ID               (opsional; kirim alert Telegram bila gagal)
Gagal dicek ulang sekali setelah RETRY_WAIT detik (hindari alert palsu saat redeploy). Exit 1 bila tetap gagal.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = (os.environ.get("STAGING_API_URL") or "https://api-production-b14f624c.up.railway.app").rstrip("/")
HOOK = (os.environ.get("STAGING_WEBHOOK_URL") or "https://webhook-receiver-production-1c0d659f.up.railway.app").rstrip("/")
RETRY_WAIT = int(os.environ.get("RETRY_WAIT") or "60")


def req(url: str, method: str = "GET", data: bytes | None = None, headers: dict | None = None) -> tuple[int, str]:
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=20) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return 0, f"{type(e).__name__}: {e}"


def checks(mode: str) -> list[tuple[str, bool, str]]:
    out: list[tuple[str, bool, str]] = []

    def add(name: str, ok: bool, detail: str = "") -> None:
        out.append((name, ok, detail[:200]))

    code, body = req(f"{API}/status")
    try:
        st = json.loads(body)
        bad = {k: v for k, v in st.get("checks", {}).items() if v != "ok"}
        add("api /status", code == 200 and st.get("status") == "ok", json.dumps(bad) if bad else "")
    except ValueError:
        add("api /status", False, f"HTTP {code} {body[:100]}")
    code, _ = req(f"{HOOK}/health")
    add("webhook /health", code == 200, f"HTTP {code}")

    if mode == "full":
        code, body = req(f"{API}/privacy")
        add("privacy berisi data PT", code == 200 and "PT Aratech Nusantara Indonesia" in body, f"HTTP {code}")
        code, _ = req(f"{API}/data-deletion")
        add("data-deletion tersedia", code == 200, f"HTTP {code}")
        code, _ = req(f"{API}/internal/telegram/me?telegram_user_id=1", headers={"Authorization": "Bearer x"})
        add("endpoint internal api tertutup dari internet (404)", code == 404, f"HTTP {code}")
        code, _ = req(f"{API}/docs")
        add("dokumentasi API tidak terbuka (404)", code == 404, f"HTTP {code}")
        code, _ = req(f"{HOOK}/webhooks/meta", "POST", b"{}", {"Content-Type": "application/json"})
        add("webhook menolak POST tanpa signature (401)", code == 401, f"HTTP {code}")
        code, _ = req(f"{HOOK}/webhooks/meta?hub.mode=subscribe&hub.verify_token=salah&hub.challenge=1")
        add("webhook menolak verify token salah (403)", code == 403, f"HTTP {code}")
        token = os.environ.get("META_VERIFY_TOKEN")
        if token:
            q = urllib.parse.urlencode({"hub.mode": "subscribe", "hub.verify_token": token, "hub.challenge": "e2e123"})
            code, body = req(f"{HOOK}/webhooks/meta?{q}")
            add("webhook verify token benar -> challenge", code == 200 and body.strip() == "e2e123", f"HTTP {code}")
    return out


def alert(failed: list[tuple[str, bool, str]]) -> None:
    tok, chat = os.environ.get("TG_BOT_TOKEN"), os.environ.get("TG_CHAT_ID")
    if not tok or not chat:
        return
    lines = ["🚨 Monitor staging ARA: ada yang GAGAL"] + [f"• {n}: {d or 'gagal'}" for n, _, d in failed]
    run = os.environ.get("GITHUB_SERVER_URL", "") + "/" + os.environ.get("GITHUB_REPOSITORY", "") + \
        "/actions/runs/" + os.environ.get("GITHUB_RUN_ID", "") if os.environ.get("GITHUB_RUN_ID") else ""
    if run:
        lines.append(run)
    data = urllib.parse.urlencode({"chat_id": chat, "text": "\n".join(lines)}).encode()
    code, body = req(f"https://api.telegram.org/bot{tok}/sendMessage", "POST", data)
    if code != 200:
        print(f"alert Telegram gagal: HTTP {code}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["monitor", "full"], default="monitor")
    args = ap.parse_args()
    results = checks(args.mode)
    if any(not ok for _, ok, _ in results) and RETRY_WAIT > 0:
        print(f"ada yang gagal, cek ulang dalam {RETRY_WAIT} dtk...")
        time.sleep(RETRY_WAIT)
        results = checks(args.mode)
    for name, ok, detail in results:
        print("[OK]   " if ok else "[GAGAL]", name, detail)
    failed = [r for r in results if not r[1]]
    if failed:
        alert(failed)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
