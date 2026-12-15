"""Tarif berversi dari price_rates (ARCHITECTURE.md 6.10). Tidak ada tarif yang di-hardcode."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

import psycopg

MILLION = Decimal(1_000_000)


class PriceNotConfigured(RuntimeError):
    """Model/unit belum punya tarif. Gateway menolak panggilan (fail closed)."""


@dataclass(frozen=True)
class Rate:
    price_usd: Decimal
    unit_basis: str  # 'per_unit' | 'per_1m'

    def cost(self, quantity: int) -> Decimal:
        if quantity < 0:
            raise ValueError("kuantitas negatif")
        if self.unit_basis == "per_1m":
            return Decimal(quantity) * self.price_usd / MILLION
        if self.unit_basis == "per_unit":
            return Decimal(quantity) * self.price_usd
        raise ValueError(f"unit_basis tidak dikenal: {self.unit_basis}")


def load_rates(conn: psycopg.Connection, service: str, model: str, *, variant: str = "",
               at: datetime | None = None) -> dict[str, Rate]:
    """Tarif yang berlaku pada waktu `at` (default: sekarang), per unit."""
    rows = conn.execute(
        """SELECT DISTINCT ON (unit) unit, price_usd, unit_basis
           FROM price_rates
           WHERE service = %s AND model = %s AND variant = %s
             AND effective_from <= coalesce(%s, now())
             AND (effective_to IS NULL OR effective_to > coalesce(%s, now()))
           ORDER BY unit, effective_from DESC""",
        (service, model, variant, at, at),
    ).fetchall()
    if not rows:
        raise PriceNotConfigured(f"tidak ada tarif untuk {service}/{model}")
    return {unit: Rate(Decimal(price), basis) for unit, price, basis in rows}


# Token cache tanpa tarif khusus ditagih dengan tarif input biasa (konservatif: cache tidak pernah lebih mahal dari
# input di provider mana pun, dan tidak pernah dianggap gratis). Mencegah panggilan yang SUDAH ditagih provider
# gagal dicatat hanya karena gateway OpenAI-compatible tiba-tiba melaporkan cached_tokens.
FALLBACK_UNIT = {"cache_read": "input_token", "cache_write": "input_token"}


def cost_usd(rates: dict[str, Rate], quantities: dict[str, int]) -> Decimal:
    """Total biaya USD. Unit dengan kuantitas > 0 tapi tanpa tarif (dan tanpa cadangan) → error, bukan gratis."""
    total = Decimal(0)
    for unit, qty in quantities.items():
        if not qty:
            continue
        rate = rates.get(unit) or rates.get(FALLBACK_UNIT.get(unit, ""))
        if rate is None:
            raise PriceNotConfigured(f"tarif untuk unit {unit!r} belum ada")
        total += rate.cost(qty)
    return total
