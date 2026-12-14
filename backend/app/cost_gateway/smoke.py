"""Uji cepat cost-gateway dari DALAM container (Railway Console / docker exec).

    python -m app.cost_gateway.smoke              # agent 'penulis'
    python -m app.cost_gateway.smoke lead_classifier

Memanggil http://localhost:8100: /health, /ready, lalu satu POST /v1/llm/complete dengan data dummy.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request

BASE = os.environ.get("COSTGW_URL", "http://localhost:8100")
PROMPT = "Tulis 1 kalimat caption Instagram untuk jasa pembuatan website ARA Technology."


def _get(path: str) -> str:
    try:
        with urllib.request.urlopen(BASE + path, timeout=10) as r:
            return f"{r.status} {r.read().decode()}"
    except urllib.error.HTTPError as e:
        return f"{e.code} {e.read().decode()}"
    except Exception as e:  # noqa: BLE001
        return f"GAGAL {type(e).__name__}: {e}"


def main() -> int:
    agent = sys.argv[1] if len(sys.argv) > 1 else "penulis"
    print("health:", _get("/health"))
    print("ready :", _get("/ready"))
    token = os.environ.get("COSTGW_SERVICE_TOKEN", "")
    if not token:
        print("COSTGW_SERVICE_TOKEN tidak ada di env")
        return 1
    body = json.dumps({"agent_role": agent, "system": "Kamu copywriter. Jawab singkat.",
                       "messages": [{"role": "user", "content": PROMPT}]}).encode()
    req = urllib.request.Request(BASE + "/v1/llm/complete", data=body, method="POST",
                                 headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            out = json.loads(r.read())
        print(f"\nBERHASIL [{agent}]\n  teks : {out['text']}\n  biaya: ${out['cost_usd']}  "
              f"stop={out['stop_reason']}  usage_event_id={out['usage_event_id']}")
        return 0
    except urllib.error.HTTPError as e:
        print(f"\nHTTP {e.code}: {e.read().decode()}")
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
