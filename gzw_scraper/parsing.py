"""HTML parsing: portable infobox extraction, listing-page tables, value sanitising and ballistics table parsing."""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

import bs4

from gzw_scraper import network

logger = logging.getLogger("gzw-scraper")

# ─── Value sanitising ───

def sanitize_value(value: str) -> str:
    """Clean up common wiki formatting artifacts in scraped values.

    Fixes issues like duplicated units (kgkg, m/s m/s), double percent
    signs, and inconsistent whitespace.
    """
    # Collapse whitespace first
    v: str = re.sub(r"\s+", " ", value).strip()
    # Fix duplicated units: "0.01 kgkg" → "0.01 kg", "830 m/s m/s" → "830 m/s"
    v = re.sub(r"\b(kg|g|lb|oz)\1\b", r"\1", v, flags=re.IGNORECASE)
    v = re.sub(r"\b(m/s)\s*\1\b", r"\1", v, flags=re.IGNORECASE)
    # Collapse duplicated seconds only in complete numeric duration values.
    v = re.sub(r"^(\d+(?:\.\d+)?)\s*s(?:\s*s)+$", r"\1s", v, flags=re.IGNORECASE)
    # Fix double percent: "+3% %" → "+3%", "-2% %" → "-2%"
    v = re.sub(r"%(\s*%)+", "%", v)
    # Remove trailing/leading whitespace again after fixes
    return v.strip()


def _own_text(node: bs4.Tag) -> str:
    """Text of a content node, leaving nested list items to be collected on their own."""
    if node.name != "li" or not node.find(["ul", "ol"]):
        return node.get_text(" ", strip=True)
    own = (s.strip() for s in node.strings if s.find_parent(["ul", "ol"]) is node.parent)
    return " ".join(s for s in own if s)


def extract_page_sections(
    soup: Optional[bs4.BeautifulSoup], fields: Dict[str, str]
) -> Dict[str, str]:
    """Extract selected MediaWiki sections as plain text.

    ``fields`` maps output field names to section headings. Section content
    stops at the next heading of equal or higher level.
    """
    if not soup or not fields:
        return {}

    def normalize(value: str) -> str:
        value = re.sub(r"\[[^]]*\]", " ", value)
        return re.sub(r"\s+", " ", value).strip().casefold()

    wanted = {normalize(section): field for field, section in fields.items()}
    root = soup.find(class_="mw-parser-output") or soup
    headings = root.find_all(re.compile(r"^h[1-6]$"))
    output: Dict[str, str] = {}
    content_tags = {"p", "li", "td", "th", "blockquote", "dd"}

    # A "*" heading collects the whole article body, for pages without a fixed layout.
    whole_page_field = next((f for f, s in fields.items() if s.strip() == "*"), None)
    if whole_page_field:
        parts = []
        seen_parts = set()
        for node in root.find_all(content_tags):
            if node.find_parent("aside") or node.find_parent(class_="toc"):
                continue
            if node.name == "li" and node.find("p"):
                continue
            if node.name in {"td", "th"} and node.find(["p", "li"]):
                continue
            text = sanitize_value(_own_text(node))
            if text and text not in seen_parts:
                parts.append(text)
                seen_parts.add(text)
        if parts:
            output[whole_page_field] = " ".join(parts)

    for heading in headings:
        headline = heading.find(class_="mw-headline")
        title = headline.get_text(" ", strip=True) if headline else heading.get_text(" ", strip=True)
        field = wanted.get(normalize(title))
        if not field:
            continue

        heading_level = int(heading.name[1])
        parts: List[str] = []
        seen_parts = set()
        for node in heading.find_all_next(True):
            if node.name and re.fullmatch(r"h[1-6]", node.name):
                if int(node.name[1]) <= heading_level:
                    break
                continue
            if node.name not in content_tags:
                continue
            if "wds-tabs__tab" in node.get("class", []):
                continue
            if node.name == "li" and node.find("p"):
                continue
            if node.name in {"td", "th"} and node.find(["p", "li"]):
                continue
            text = sanitize_value(_own_text(node))
            if text and text not in seen_parts:
                parts.append(text)
                seen_parts.add(text)
        if parts:
            output[field] = " ".join(parts)

    return output


# ─── Infobox parsing ───

INFOBOX_TYPE_ALIASES = {"Crating Material": "Crafting Material"}


def parse_infobox(soup: Optional[bs4.BeautifulSoup]) -> Dict[str, str]:
    """Extract key-value pairs from a portable infobox, safely.

    Args:
        soup: BeautifulSoup object of a wiki page.

    Returns:
        Dictionary of infobox field -> value, plus optional '_image' key.
    """
    data: Dict[str, str] = {}
    if not soup:
        return data
    try:
        infobox = (
            soup.find("aside", class_=lambda c: c and "portable-infobox" in str(c))
            if soup else None
        )
        if not infobox:
            return data
        for data_item in infobox.find_all("div", class_="pi-data"):
            try:
                label_el = data_item.find("h3", class_="pi-data-label")
                value_el = data_item.find("div", class_="pi-data-value")
                if label_el and value_el:
                    # Hover tooltips sit inside the label; keep only the label text.
                    label_parts = [s.strip() for s in label_el.find_all(string=True) if not s.find_parent(class_="tooltip-contents")]
                    label: str = " ".join(p for p in label_parts if p).lower().replace(" ", "_")
                    value: str = value_el.get_text(" ", strip=True)
                    value = sanitize_value(value)
                    if label == "type":
                        value = INFOBOX_TYPE_ALIASES.get(value, value)
                    label = {"armor_class": "nij_class", "inventory_layout_(x/y)": "grid_size"}.get(label, label)
                    data[label] = value
            except Exception as exc:
                logger.debug("Skipping unparsable infobox row: %s", exc)
                continue
        # Get image from infobox (including image collections)
        try:
            # Try direct img first (most common)
            img = infobox.find("img")
            if img and img.get("src"):
                src = img["src"]
                if "data-src" in img.attrs and ("base64" in src or not src.startswith("http")):
                    src = img["data-src"]
                data["_image"] = src
            else:
                # Try pi-image-collection (some pages use this)
                collection = infobox.find("div", class_="pi-image-collection")
                if collection:
                    img = collection.find("img")
                    if img and img.get("src"):
                        src = img["src"]
                        if "data-src" in img.attrs and ("base64" in src or not src.startswith("http")):
                            src = img["data-src"]
                        data["_image"] = src
        except Exception as exc:
            logger.debug("Could not read infobox image: %s", exc)
    except Exception as exc:
        logger.debug("parse_infobox error: %s", exc)
    return data


# ─── Listing-page tables ───

def extract_listing_rows(soup: bs4.BeautifulSoup) -> List[Dict[str, str]]:
    """Extract raw name/icon/field rows from every parseable listing table.

    Shared by the listing-page scraper: finds wikitable/article-table/
    sortable/fandom-table tables with a 'name' (or 'icon') column and
    yields one row dict per data row, including resolved image URLs
    (Fandom lazy-load ``data-src`` aware).
    """
    rows: List[Dict[str, str]] = []
    for table in soup.find_all("table", class_=re.compile(r"wikitable|article-table|sortable|fandom-table")):
        table_rows = table.find_all("tr")
        if len(table_rows) < 2:
            continue

        headers: List[str] = []
        for cell in table_rows[0].find_all(["th", "td"]):
            text: str = cell.get_text(" ", strip=True)
            text = re.sub(r"\s+", " ", text).strip()
            headers.append(text.lower())

        name_column = next((index for index, header in enumerate(headers) if "name" in header), None)

        has_name: bool = any("name" in h for h in headers)
        has_icon: bool = any("icon" in h for h in headers)
        if not has_name and not has_icon:
            continue

        for row in table_rows[1:]:
            cells = row.find_all(["td", "th"])
            if not cells:
                continue

            row_data: Dict[str, str] = {}
            img_url: str = ""
            page_title: str = ""
            for j, cell in enumerate(cells):
                col_name: str = headers[j] if j < len(headers) else f"col_{j}"
                text = cell.get_text(" ", strip=True)
                text = sanitize_value(text)
                img_tag = cell.find("img")
                if img_tag:
                    src: str = img_tag.get("src", "")
                    if "base64" in src or not src.startswith("http"):
                        data_src: str = img_tag.get("data-src", "")
                        if data_src.startswith("http"):
                            src = data_src
                    if src.startswith("http"):
                        img_url = src
                if j == name_column:
                    link = cell.find("a", href=True)
                    if link:
                        path = urlsplit(link["href"]).path
                        if path.startswith("/wiki/"):
                            target = unquote(path[len("/wiki/"):]).replace("_", " ").strip()
                            if target and not target.startswith(("File:", "Category:", "Template:")):
                                page_title = target
                row_data[col_name] = text

            rows.append({
                **row_data,
                "_img_url": img_url,
                **({"_page_title": page_title} if page_title else {}),
            })

    return rows


# ─── Ballistics table ───

BALLISTICS_ARMOR_CLASSES: Tuple[str, ...] = (
    "I", "IIA", "IIA+", "IIIA", "IIIA+", "III", "III+", "III++",
)


def _normalise_ammo_name(value: str) -> str:
    """Normalise chart names enough to match scraped ammo records."""
    return re.sub(r"\s+", " ", value.replace("\xa0", " ")).strip().lower()


def scrape_ballistics_penetration() -> Dict[str, Optional[str]]:
    """Read the wiki Ballistics table and return ammo stopping thresholds.

    The ammo infoboxes do not consistently expose penetration data. The
    Ballistics article is the authoritative table used by the wiki itself and
    contains the 0/1/2 effectiveness values for every caliber. A row whose
    values are all zero is deliberately returned as ``None`` so consumers can
    render it as ineffective at every armor level.
    """
    soup = network.parse_page("Ballistics")
    if not soup:
        logger.warning("Could not load Ballistics page; keeping existing ammo penetration data")
        return {}

    thresholds: Dict[str, Optional[str]] = {}
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header = [re.sub(r"\s+", " ", cell.get_text(" ", strip=True)).lower() for cell in rows[0].find_all(["th", "td"])]
        if not any("effectiveness" in value for value in header):
            continue

        for row in rows[1:]:
            cells = row.find_all(["td", "th"])
            values = [re.sub(r"\s+", " ", cell.get_text(" ", strip=True)) for cell in cells]
            if len(values) < len(BALLISTICS_ARMOR_CLASSES):
                continue

            ammo_name = ""
            links = row.find_all("a")
            if len(links) >= 2:
                ammo_name = re.sub(r"\s+", " ", links[1].get_text(" ", strip=True))
            elif links:
                candidate = re.sub(r"\s+", " ", links[0].get_text(" ", strip=True))
                if (
                    len(values) >= 2
                    and values[0] == candidate
                    and re.search(r"\d+(?:\.\d+)?x\d+mm", values[0], re.IGNORECASE)
                    and values[1]
                    and not re.fullmatch(r"[+-]?[\d.]+(?:%| m/s)?", values[1])
                ):
                    caliber_match = re.search(r"\d+(?:\.\d+)?x\d+mm", values[0], re.IGNORECASE)
                    ammo_name = f"{caliber_match.group(0)} {values[1]}" if caliber_match else ""
                else:
                    ammo_name = candidate
            if not ammo_name:
                continue

            effectiveness: List[int] = []
            for value in values[-len(BALLISTICS_ARMOR_CLASSES):]:
                match = re.fullmatch(r"[012]", value)
                if not match:
                    effectiveness = []
                    break
                effectiveness.append(int(value))
            if not effectiveness:
                continue

            effective_indexes = [index for index, level in enumerate(effectiveness) if level > 0]
            if not effective_indexes:
                thresholds[_normalise_ammo_name(ammo_name)] = None
                continue

            last_index = effective_indexes[-1]
            if effectiveness[last_index] == 1:
                threshold = BALLISTICS_ARMOR_CLASSES[last_index]
            elif last_index + 1 < len(BALLISTICS_ARMOR_CLASSES):
                threshold = BALLISTICS_ARMOR_CLASSES[last_index + 1]
            else:
                # The app includes IV/IV+, while the wiki table currently ends
                # at III++. A fully effective III++ row therefore stops at IV.
                threshold = "IV"
            thresholds[_normalise_ammo_name(ammo_name)] = threshold

    # Some legacy rows use the caliber/category link as the name while the
    # actual round name is plain text in the next cell (currently 7.62x25 FMJ).
    legacy_fmj_key = _normalise_ammo_name("7.62x25mm Tokarev")
    if legacy_fmj_key in thresholds:
        thresholds[_normalise_ammo_name("7.62x25mm FMJ")] = thresholds.pop(legacy_fmj_key)

    logger.info("Ballistics table provided penetration data for %d ammo rows", len(thresholds))
    return thresholds


def apply_ballistics_penetration(items: List[Dict[str, object]], thresholds: Dict[str, Optional[str]]) -> int:
    """Apply Ballistics-table thresholds to scraped ammo items."""
    updated = 0
    for item in items:
        key = _normalise_ammo_name(str(item.get("name", "")))
        if key not in thresholds:
            continue
        threshold = thresholds[key]
        if threshold is None:
            # Keep an explicit marker instead of deleting the field. This makes
            # the source decision visible in gzw-data and survives future
            # scraper runs without relying on stale field preservation.
            item["stopped_by_armor_class"] = "NIJ 0"
        else:
            item["stopped_by_armor_class"] = f"NIJ {threshold}"
        updated += 1
    return updated


# ─── Hideout tables ───

def _slug(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")


def _heading_text(heading: bs4.element.Tag) -> str:
    headline = heading.find(class_="mw-headline")
    return (headline or heading).get_text(" ", strip=True)


def _link_names(cell: bs4.element.Tag) -> List[str]:
    """Item names linked inside a cell, in order, without file links or repeats."""
    names: List[str] = []
    for anchor in cell.find_all("a"):
        title = (anchor.get("title") or "").strip()
        if not title or title.startswith(("File:", "Special:")) or title in names:
            continue
        names.append(title)
    if names:
        return names
    text = re.sub(r"File:\S.*?\.(?:png|jpg|jpeg|gif|webp)", " ", cell.get_text(" ", strip=True), flags=re.IGNORECASE)
    return [part.strip() for part in text.split("+") if part.strip()]


def parse_hideout_modules(soup: Optional[bs4.BeautifulSoup]) -> List[Dict[str, object]]:
    """Parse the per-module upgrade tables of the Hideout page into one record per module level.

    Each table starts with a one-cell title row (the module) followed by a
    ``Level | Requirements | Function`` header. The room is the closest
    preceding level-3 heading.
    """
    if not soup:
        return []
    root = soup.find(class_="mw-parser-output") or soup
    room = ""
    records: List[Dict[str, object]] = []
    for element in root.find_all(["h2", "h3", "table"]):
        if element.name == "h2":
            room = ""
            continue
        if element.name == "h3":
            room = _heading_text(element)
            continue
        rows = element.find_all("tr")
        if len(rows) < 3:
            continue
        header = [cell.get_text(" ", strip=True).lower() for cell in rows[1].find_all(["th", "td"])]
        if header[:3] != ["level", "requirements", "function"]:
            continue
        module = rows[0].get_text(" ", strip=True)
        last_level = 0
        for row in rows[2:]:
            cells = row.find_all(["th", "td"])
            if len(cells) < 3 or not cells[0].get_text(strip=True).isdigit():
                continue
            level = int(cells[0].get_text(strip=True))
            if level <= last_level:
                # The wiki occasionally repeats a level number; levels only ever ascend.
                logger.warning("Hideout module '%s': level %d repeated, treating it as level %d", module, level, last_level + 1)
                level = last_level + 1
            last_level = level
            requirements: List[Dict[str, object]] = []
            for entry in cells[1].find_all("li") or [cells[1]]:
                text = sanitize_value(entry.get_text(" ", strip=True))
                money = re.match(r"^(?:\d+\s+)?\$([\d,]+)", text)
                match = re.match(r"^(\d+)\s+(.+)$", text)
                if money:
                    requirements.append({"name": "Dollars", "quantity": int(money.group(1).replace(",", ""))})
                elif match:
                    requirements.append({"name": match.group(2), "quantity": int(match.group(1))})
                elif text:
                    requirements.append({"name": text, "quantity": 1})
            function = sanitize_value(" ".join(li.get_text(" ", strip=True) for li in cells[2].find_all("li")) or cells[2].get_text(" ", strip=True))
            records.append({
                # Room is part of the name: some modules (Storage Equipment) exist in two rooms.
                "name": f"{module} Level {level} ({room})" if room else f"{module} Level {level}",
                "id": _slug(f"{room} {module} level {level}"),
                "room": room,
                "module": module,
                "level": level,
                "requirements": requirements,
                "requirements_text": ", ".join(f"{r['quantity']} {r['name']}" for r in requirements),
                "function": function,
            })
    return records


def parse_disassembly_recipes(soup: Optional[bs4.BeautifulSoup]) -> List[Dict[str, object]]:
    """Parse the Hideout disassembly recipe table (item -> duration -> outcome)."""
    if not soup:
        return []
    records: List[Dict[str, object]] = []
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 3:
            continue
        header = [cell.get_text(" ", strip=True).lower() for cell in rows[1].find_all(["th", "td"])]
        if header[:1] != ["disassembled item"]:
            continue
        for row in rows[2:]:
            cells = row.find_all(["th", "td"])
            if len(cells) < 5:
                continue
            inputs = _link_names(cells[0])
            outputs = _link_names(cells[-1])
            if not inputs or not outputs:
                continue
            item = inputs[0]
            records.append({
                "name": item,
                "id": _slug(item),
                "duration": sanitize_value(cells[2].get_text(" ", strip=True)),
                "outcome": outputs,
                "outcome_text": ", ".join(outputs),
            })
    return records


# ─── Experience tables ───

def _to_int(value: str) -> Optional[int]:
    digits = re.sub(r"[^\d]", "", value)
    return int(digits) if digits else None


def parse_experience_actions(soup: Optional[bs4.BeautifulSoup]) -> List[Dict[str, object]]:
    """Parse the 'Actions granting EXP' tables (title row, then ``Type | Experience`` rows)."""
    if not soup:
        return []
    records: List[Dict[str, object]] = []
    seen: set = set()
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 3:
            continue
        header = [cell.get_text(" ", strip=True).lower() for cell in rows[1].find_all(["th", "td"])]
        if header[:2] != ["type", "experience"]:
            continue
        category = rows[0].get_text(" ", strip=True)
        for row in rows[2:]:
            cells = row.find_all(["th", "td"])
            experience = _to_int(cells[1].get_text(" ", strip=True)) if len(cells) >= 2 else None
            action = sanitize_value(cells[0].get_text(" ", strip=True)) if cells else ""
            if experience is None or not action:
                continue
            # Plain action name unless two tables use the same label.
            name = action if action not in seen else f"{action} ({category})"
            if name in seen:
                continue
            seen.add(name)
            records.append({
                "name": name,
                "id": _slug(name),
                "category": category,
                "action": action,
                "experience": experience,
            })
    return records


def parse_experience_levels(soup: Optional[bs4.BeautifulSoup]) -> List[Dict[str, object]]:
    """Parse the level table (``Icon | Level | Level Threshold | Rewards``).

    The icon column uses rowspans, so most rows have three cells instead of four.
    The threshold is the total experience needed to reach the level.
    """
    if not soup:
        return []
    records: List[Dict[str, object]] = []
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 3:
            continue
        header = [cell.get_text(" ", strip=True).lower() for cell in rows[0].find_all(["th", "td"])]
        if "level threshold" not in header:
            continue
        for row in rows[1:]:
            cells = row.find_all(["th", "td"])
            if len(cells) < 3:
                continue
            offset = 1 if len(cells) >= 4 else 0
            level_text = cells[offset].get_text(strip=True)
            level = int(level_text) if level_text.isdigit() else None
            threshold = _to_int(cells[offset + 1].get_text(" ", strip=True))
            if level is None or threshold is None:
                continue
            rewards_cell = cells[offset + 2] if len(cells) > offset + 2 else None
            rewards: List[str] = _link_names(rewards_cell) if rewards_cell and rewards_cell.get_text(strip=True) else []
            records.append({
                "name": f"Level {level}",
                "id": f"level-{level}",
                "level": level,
                "threshold": threshold,
                "rewards": rewards,
                "rewards_text": ", ".join(rewards),
            })
    return records


# ─── Trading page ───

def _clean_list_text(value: str) -> str:
    """Tidy comma-separated wiki text such as 'Weapons , Ammunition ,'."""
    return re.sub(r"\s+,", ",", sanitize_value(value)).strip()


def parse_trading_vendors(soup: Optional[bs4.BeautifulSoup]) -> List[Dict[str, object]]:
    """Parse the Trading page vendor table (``Nickname | Name | Image | Sells | Buys``)."""
    if not soup:
        return []
    records: List[Dict[str, object]] = []
    for table in soup.find_all("table"):
        rows = table.find_all("tr")
        if len(rows) < 2:
            continue
        header = [cell.get_text(" ", strip=True).lower() for cell in rows[0].find_all(["th", "td"])]
        if header[:1] != ["nickname"] or "sells" not in header or "buys" not in header:
            continue
        sells_index, buys_index = header.index("sells"), header.index("buys")
        for row in rows[1:]:
            cells = row.find_all(["th", "td"])
            if len(cells) <= max(sells_index, buys_index):
                continue
            nickname = sanitize_value(cells[0].get_text(" ", strip=True))
            if not nickname:
                continue
            records.append({
                "name": nickname,
                "id": _slug(nickname),
                "sells": _clean_list_text(cells[sells_index].get_text(" ", strip=True)),
                "buys": _clean_list_text(cells[buys_index].get_text(" ", strip=True)),
            })
    return records

