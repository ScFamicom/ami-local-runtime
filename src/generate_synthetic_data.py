"""Deterministic synthetic PME financial workbook generator.

Generates ``data/pme_financial_master.xlsx`` with realistic "dirty" cells
(French accounting negatives in parentheses, French decimal commas, euro
symbols, non-breaking spaces) so the sanitizer robustness can be demonstrated.

Fully deterministic: fixed seed = 42.

Usage:
    python src/generate_synthetic_data.py --rows 100000
    python src/generate_synthetic_data.py --rows 2000   # light test file
"""

from __future__ import annotations

import argparse
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

SEED = 42

COLUMNS: list[str] = [
    "tx_id",
    "date_op",
    "entite_site",
    "cat_produit",
    "code_commercial",
    "ca_brut_eur",
    "cout_achat_eur",
    "remise_client_pct",
    "marge_nette_eur",
    "salaire_resp_eur",
    "statut_reglement",
]

ENTITES: list[str] = ["PME-FR-PAR", "PME-FR-LYO", "PME-FR-NCE", "PME-BE-BRU", "PME-CH-GVA"]
CATEGORIES: list[str] = ["Hardware", "Software Licence", "Services", "Maintenance", "Formation"]
CODES_COMMERCIAUX: list[str] = [f"COM-{i:02d}" for i in range(1, 13)]
STATUTS: list[str] = ["Regle", "En attente", "En retard", "Contentieux"]
STATUT_WEIGHTS: list[float] = [0.62, 0.23, 0.10, 0.05]

# Monthly gross salary per entity/site (EUR) — direction-only data.
SALAIRE_PAR_ENTITE: dict[str, Decimal] = {
    "PME-FR-PAR": Decimal("6200.00"),
    "PME-FR-LYO": Decimal("5400.00"),
    "PME-FR-NCE": Decimal("5100.00"),
    "PME-BE-BRU": Decimal("5800.00"),
    "PME-CH-GVA": Decimal("7500.00"),
}

NBSP = "\u00a0"  # non-breaking space
NNBSP = "\u202f"  # narrow non-breaking space


def _fmt_fr(value: Decimal, negative_in_parens: bool = True) -> str:
    """Format a Decimal the French way: NBSP thousands separator, comma decimal."""
    q = value.quantize(Decimal("0.01"))
    sign = ""
    if q < 0:
        sign = "-"
        q = -q
    int_part, frac_part = str(q).split(".")
    # group thousands with NBSP
    groups: list[str] = []
    while int_part:
        groups.insert(0, int_part[-3:])
        int_part = int_part[:-3]
    body = NBSP.join(groups) + "," + frac_part
    if sign:
        return f"({body})" if negative_in_parens else f"-{body}"
    return body


def dirty_numeric(value: Decimal, rng: random.Random) -> str:
    """Return a deliberately 'dirty' string representation of a numeric value."""
    variant = rng.randrange(4)
    if variant == 0:  # French accounting negative in parentheses + NBSP + euro
        return f"({_fmt_fr(-abs(value))})" if value < 0 else f"({_fmt_fr(value)}{NBSP}\u20ac)"
    if variant == 1:  # euro prefix, comma decimal, NBSP thousands
        return f"\u20ac{NNBSP}{_fmt_fr(value)}"
    if variant == 2:  # trailing euro sign, comma decimal
        return f"{_fmt_fr(value)}{NNBSP}\u20ac"
    # variant == 3: dot thousands + comma decimal ("1.250,50")
    q = value.quantize(Decimal("0.01"))
    s = f"{abs(q):,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"-{s}" if q < 0 else s


def generate_rows(n_rows: int, seed: int = SEED) -> list[list[object]]:
    """Generate ``n_rows`` deterministic rows (header excluded)."""
    rng = random.Random(seed)
    start = date(2024, 1, 1)
    rows: list[list[object]] = []
    dirty_target = 0.03  # ~3% dirty numeric cells
    for i in range(1, n_rows + 1):
        entite = rng.choice(ENTITES)
        categorie = rng.choice(CATEGORIES)
        code_com = rng.choice(CODES_COMMERCIAUX)
        d = start + timedelta(days=rng.randrange(0, 730))
        statut = rng.choices(STATUTS, weights=STATUT_WEIGHTS, k=1)[0]

        ca_brut = Decimal(str(round(rng.uniform(150.0, 48000.0), 2)))
        remise_pct = Decimal(str(round(rng.uniform(0.0, 20.0), 2)))
        # cost ratio 0.35..0.95 of gross CA => plenty of margin alerts < 15%
        cout_achat = (ca_brut * Decimal(str(round(rng.uniform(0.35, 0.95), 4)))).quantize(Decimal("0.01"))
        ca_net = (ca_brut * (Decimal("1") - remise_pct / Decimal("100"))).quantize(Decimal("0.01"))
        marge_nette = (ca_net - cout_achat).quantize(Decimal("0.01"))
        salaire = SALAIRE_PAR_ENTITE[entite]

        numerics = [ca_brut, cout_achat, remise_pct, marge_nette, salaire]
        row: list[object] = [
            f"TX-{i:06d}",
            d.isoformat(),
            entite,
            categorie,
            code_com,
            ca_brut,
            cout_achat,
            remise_pct,
            marge_nette,
            salaire,
            statut,
        ]
        # inject ~3% dirty cells into the numeric columns (indexes 5..9)
        for idx in range(5, 10):
            if rng.random() < dirty_target:
                row[idx] = dirty_numeric(numerics[idx - 5], rng)
        rows.append(row)
    return rows


def write_workbook(rows: list[list[object]], output: Path) -> Path:
    """Write rows to an .xlsx file (write-only mode => fast for 100k rows)."""
    output.parent.mkdir(parents=True, exist_ok=True)
    wb = Workbook(write_only=True)
    ws = wb.create_sheet("financial_ledger")
    ws.append(COLUMNS)
    for r in rows:
        ws.append(r)
    wb.save(output)
    return output


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the synthetic PME financial master workbook.")
    parser.add_argument("--rows", type=int, default=100_000, help="number of data rows (default: 100000)")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).resolve().parent.parent / "data" / "pme_financial_master.xlsx",
        help="output .xlsx path (default: data/pme_financial_master.xlsx)",
    )
    parser.add_argument("--seed", type=int, default=SEED, help="RNG seed (default: 42, deterministic)")
    args = parser.parse_args(argv)

    rows = generate_rows(args.rows, seed=args.seed)
    out = write_workbook(rows, args.output)
    print(f"[generate_synthetic_data] wrote {args.rows} rows -> {out} (seed={args.seed})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
