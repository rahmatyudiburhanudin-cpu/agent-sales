"""CLI admin harga model (jarang berubah) — jalankan di container cost-gateway.

    python -m app.cost_gateway.admin_cli prices
    python -m app.cost_gateway.admin_cli price --service deepseek --model deepseek-v4-1-flash \\
        --unit input_token --basis per_1m --usd 0.15 --admin-user 1

Tarif lama ditutup (effective_to = sekarang), tarif baru berlaku sekarang; tercatat di audit_log.
DSN: COSTGW_DATABASE_URL (app_costgw).
"""
from __future__ import annotations

import argparse
import os
import sys
from decimal import Decimal

import psycopg

from .admin import InvalidBudget, set_price


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.cost_gateway.admin_cli")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prices")
    p = sub.add_parser("price")
    p.add_argument("--service", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--unit", required=True)
    p.add_argument("--basis", required=True, choices=["per_1m", "per_unit"])
    p.add_argument("--usd", required=True, type=Decimal)
    p.add_argument("--admin-user", required=True, type=int)
    args = ap.parse_args(argv)
    with psycopg.connect(os.environ["COSTGW_DATABASE_URL"], autocommit=True) as conn:
        if args.cmd == "prices":
            for row in conn.execute("SELECT service, model, unit, unit_basis, price_usd, effective_from::date "
                                    "FROM price_rates WHERE effective_to IS NULL ORDER BY service, model, unit"):
                print(*row, sep=" | ")
            return 0
        try:
            print(set_price(conn, service=args.service, model=args.model, unit=args.unit, unit_basis=args.basis,
                            price_usd=args.usd, admin_user_id=args.admin_user))
        except InvalidBudget as e:
            print(f"ditolak: {e}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
