"""Keep published wiki datasets and derived inventories consistent."""
from __future__ import annotations

import json
import logging
import re
from decimal import Decimal
from pathlib import Path

logger = logging.getLogger("gzw-scraper")

# Reviewed wiki renames; game IDs IS_Misc_HyperboreaCigarettes and
# IS_Helmet_Lshz1_Black confirm the two display-name changes. No fuzzy matching.
REVIEWED_RENAMES = {
    "Hyperborea Cigarettes": "Noir Mist Cigarettes",
    "LSHZ 1+ (Black)": "LShZ 1+",
    "Civilian Trekstars 70L Backpack": "Civilian Trekstars 70L",
    "Scorpion OCP Convoy Pack": "Scorpion OCP Convoy Pack (Coyote)",
    "Lamang Army Forces": "Lamang Armed Forces",
    "Rebels / Bandits (Tier 1 areas)": "Lamang Liberation Army / Bandits (Tier 1 areas)",
    "6B23-1(Digital)": "6B23-1 (Digital)",
    "6B23-1(Flora)": "6B23-1 (Flora)",
    "SK-S Ballistic Vest": "SK-S Vest",
    "Mich TC-2000 (Ranger Green)": "MICH TC-2000 (Green)",
    # Wiki renames that match the gzwitems.com names.
    "9x19mm Xtreme Penetrator P+": "9x19mm Xtreme Penetrator +P",
    "Petrolatum": "White Petrolatum",
    "Sewing Set": "Sewing Kit",
    "5.56x45mm M193": "5.56x45mm FMJ (M193)",
    "Tactical Muzzle Break": "Tactical Muzzle Brake",
    "Firebrand's AK 5.45x39mm 30-Round Black Magazine": "Firebrand's AK 5.45×39mm 30-Round Black Magazine",
    "Schmeisser AK 7.62x39 60-round Magazine": "AK 7.62x39 Schmeisser 60-round Magazine",
    "M700 MODX Handguard": "M700 MOD*X Handguard",
    "AK Handguard Romanian Dong": "AK Handguard \"Romanian Dong\"",
    "AK Handguard Romanian Shark": "AK Handguard \"Romanian Shark\"",
    # Firearm category pages replaced the old Weapons pages (the old titles were deleted).
    "Beretta M9A1": "M9A1",
    "Colt Combat Commander": "Colt 1911 Commander",
    "Laugo alien": "Alien",
    "M14 Rifle": "M14",
    "M16 A1": "M16A1",
    "M1A Rifle": "M1A",
    "M201C": "M-201C",
    "SVD": "SVD Dragunov",
    "VZ. 58": "Sa vz. 58",
    "GSSH-01": "Active headset GSSh-01",
    "Wallet": "Leather Wallet",
}


def canonical_name(name: str) -> str:
    return REVIEWED_RENAMES.get(name, name).casefold()


def load_published_wiki_data(directory: Path) -> dict[str, list[dict]]:
    datasets = {}
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("_"):
            continue
        try:
            records = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("Could not read published dataset %s: %s", path.name, exc)
            continue
        if isinstance(records, list) and all(isinstance(row, dict) for row in records):
            datasets[path.name] = records
    return datasets


def preserve_record_ids(items: list[dict], previous: list[dict]) -> None:
    """Keep existing IDs for exact names and explicitly reviewed renamed records."""
    index: dict[str, set[str]] = {}
    for record in previous:
        name, record_id = record.get("name"), record.get("id")
        if isinstance(name, str) and isinstance(record_id, str):
            index.setdefault(canonical_name(name), set()).add(record_id)
    incoming_ids = {record.get("id") for record in items}
    for record in items:
        name = record.get("name")
        candidates = index.get(canonical_name(name), set()) if isinstance(name, str) else set()
        if len(candidates) == 1:
            record_id = next(iter(candidates))
            if record_id == record.get("id") or record_id not in incoming_ids:
                incoming_ids.discard(record.get("id"))
                record["id"] = record_id
                incoming_ids.add(record_id)


def fill_shared_sell_prices(datasets: dict[str, list[dict]]) -> None:
    """Fill gaps only from an unambiguous current price for the same wiki record."""
    index: dict[str, dict[str, dict]] = {}
    for records in datasets.values():
        for record in records:
            price, name = record.get("sell_price"), record.get("name")
            if isinstance(name, str) and isinstance(price, str) and price.startswith("$"):
                index.setdefault(canonical_name(name), {})[price] = record
    for records in datasets.values():
        for record in records:
            if record.get("sell_price") or not isinstance(record.get("name"), str):
                continue
            prices = index.get(canonical_name(record["name"]), {})
            if len(prices) == 1:
                price, source = next(iter(prices.items()))
                record["sell_price"] = price
                if source.get("sell_price_source"):
                    record["sell_price_source"] = source["sell_price_source"]


def fill_provision_totals(datasets: dict[str, list[dict]]) -> None:
    """Derive per-cell totals from explicit per-charge fields, never listing totals."""
    consumables: dict[str, list[dict]] = {}
    for filename in ("food.json", "drink.json"):
        for row in datasets.get(filename, []):
            if isinstance(row.get("name"), str):
                consumables.setdefault(canonical_name(row["name"]), []).append(row)
    for record in datasets.get("provisions.json", []):
        for nutrient in ("energy", "hydration"):
            field = f"total_{nutrient}_per_grid"
            if record.get(f"{field}_source") == "computed-from-current-nutrition":
                record.pop(field, None)
                record.pop(f"{field}_source", None)
        matches = consumables.get(canonical_name(record.get("name", "")), [])
        if len(matches) != 1:
            continue
        source = matches[0]
        charges = str(source.get("charges", ""))
        grid = re.fullmatch(r"(\d+)\s*x\s*(\d+)", str(source.get("grid_size", "")))
        if not re.fullmatch(r"\d+", charges) or not grid:
            continue
        cells = int(grid[1]) * int(grid[2])
        if cells <= 0 or int(charges) <= 0:
            continue
        for nutrient in ("energy", "hydration"):
            field = f"total_{nutrient}_per_grid"
            source_field = "energy_per_charge" if nutrient == "energy" else "hydratation_per_charge"
            value = str(source.get(source_field, ""))
            if field in record or not re.fullmatch(r"[+-]?\d+(?:\.\d+)?", value):
                continue
            total = Decimal(value) * int(charges) / cells
            text = format(total, "f")
            if "." in text:
                text = text.rstrip("0").rstrip(".")
            record[field] = ("+" if total > 0 else "") + text
            record[f"{field}_source"] = "computed-from-current-nutrition"


def refresh_medical_effects(items: list[dict]) -> None:
    """Keep the legacy effect field consistent with current structured effects."""
    effect_fields = ("effects", "intoxication", "pain", "organs", "livers", "heart", "blood", "radiations", "hydratation_per_charge")
    for record in items:
        effects = [f"{field}: {record[field]}" for field in effect_fields if record.get(field)]
        if effects:
            if record.get("duration"):
                effects.append(f"duration: {record['duration']}")
            record["effect"] = "; ".join(effects)
