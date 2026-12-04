"""Open Food Facts: barcode lookup, product search and a plain-language product rating.

Data from Open Food Facts is under ODbL; we cache single products and search results are fetched live, never
bulk-copied. The rating is our own, in code: UK Food Standards Agency front-of-pack traffic-light thresholds
per 100 g (the published "Guide to creating a front of pack nutrition label", 2016), adjusted for how processed
the product is (NOVA group) and for fibre and protein. Nutri-Score and NOVA are shown as Open Food Facts gives them.
"""

from __future__ import annotations

import json
import re
import sqlite3

import httpx

URL = "https://world.openfoodfacts.org/api/v2/product/{code}.json"
SEARCH_URL = "https://search.openfoodfacts.org/search"
FIELDS = ("product_name,brands,nutriments,serving_quantity,serving_size,quantity,nutriscore_grade,nova_group,"
          "ingredients_text,ingredients_text_en,allergens_tags,traces_tags,additives_tags,ingredients_analysis_tags,"
          "image_front_small_url,categories_tags")
HEADERS = {"User-Agent": "HealthBuddy/0.2 (nutrition app for families)"}
CACHE_VERSION = 2  # bump when FIELDS or the payload shape changes, so old cache rows are refetched

OFF_ALLERGENS = {"en:peanuts": "peanut", "en:nuts": "tree_nut", "en:milk": "milk", "en:eggs": "egg",
                 "en:gluten": "gluten", "en:soybeans": "soy", "en:fish": "fish", "en:crustaceans": "shellfish",
                 "en:molluscs": "shellfish", "en:sesame-seeds": "sesame"}

# Per 100 g (food) and per 100 ml (drinks): (low at or below, high above). FSA 2016 guidance, Table 1.
LIMITS = {
    "food": {"fat": (3, 17.5), "saturated-fat": (1.5, 5), "sugars": (5, 22.5), "salt": (0.3, 1.5)},
    "drink": {"fat": (1.5, 8.75), "saturated-fat": (0.75, 2.5), "sugars": (2.5, 11.25), "salt": (0.3, 0.75)},
}
PENALTY = {"fat": (8, 15), "saturated-fat": (10, 25), "sugars": (10, 25), "salt": (10, 25)}  # (medium, high)

# Common additives by E number, names only (no health claims).
ADDITIVES = {
    "e100": "Curcumin (colour)", "e102": "Tartrazine (colour)", "e110": "Sunset yellow (colour)", "e122": "Carmoisine (colour)",
    "e124": "Ponceau 4R (colour)", "e129": "Allura red (colour)", "e133": "Brilliant blue (colour)", "e150a": "Caramel (colour)",
    "e150d": "Sulphite ammonia caramel (colour)", "e160a": "Carotenes (colour)", "e160c": "Paprika extract (colour)",
    "e171": "Titanium dioxide (colour)", "e202": "Potassium sorbate (preservative)", "e211": "Sodium benzoate (preservative)",
    "e220": "Sulphur dioxide (preservative)", "e223": "Sodium metabisulphite (preservative)", "e250": "Sodium nitrite (preservative)",
    "e282": "Calcium propionate (preservative)", "e300": "Ascorbic acid (antioxidant)", "e306": "Tocopherols (antioxidant)",
    "e319": "TBHQ (antioxidant)", "e320": "BHA (antioxidant)", "e322": "Lecithins (emulsifier)", "e322i": "Lecithin (emulsifier)",
    "e330": "Citric acid (acidity regulator)", "e331": "Sodium citrates (acidity regulator)", "e338": "Phosphoric acid",
    "e407": "Carrageenan (thickener)", "e410": "Locust bean gum (thickener)", "e412": "Guar gum (thickener)",
    "e414": "Gum arabic (thickener)", "e415": "Xanthan gum (thickener)", "e420": "Sorbitol (sweetener)",
    "e450": "Diphosphates (raising agent)", "e471": "Mono- and diglycerides (emulsifier)", "e500": "Sodium carbonates (raising agent)",
    "e500ii": "Sodium bicarbonate (raising agent)", "e503": "Ammonium carbonates (raising agent)", "e508": "Potassium chloride",
    "e621": "Monosodium glutamate (flavour enhancer)", "e627": "Disodium guanylate (flavour enhancer)",
    "e631": "Disodium inosinate (flavour enhancer)", "e635": "Disodium ribonucleotides (flavour enhancer)",
    "e950": "Acesulfame K (sweetener)", "e951": "Aspartame (sweetener)", "e955": "Sucralose (sweetener)",
    "e960": "Steviol glycosides (sweetener)", "e1422": "Acetylated distarch adipate (thickener)",
}


class NotFound(LookupError):
    pass


def valid(code: str) -> bool:
    return bool(re.fullmatch(r"\d{8,14}", code))


def _num(v) -> float | None:
    try:
        return None if v is None or v == "" else float(v)
    except (TypeError, ValueError):
        return None


def _tags(p: dict) -> dict:
    """Diet and allergen tags from the product's declared allergens and ingredient analysis (tags.tag reads these)."""
    allergens = sorted({OFF_ALLERGENS[t] for t in p.get("allergens_tags") or [] if t in OFF_ALLERGENS})
    analysis = set(p.get("ingredients_analysis_tags") or [])
    kind = ("nonveg" if "en:non-vegetarian" in analysis
            else "veg" if analysis & {"en:vegetarian", "en:vegan"} else "unknown")
    if kind == "veg" and "egg" in allergens:
        kind = "egg"
    return {"allergens": allergens, "kind": kind, "jain_ok": None}


def rate(per100: dict, kind: str, nova: int | None) -> dict:
    """Our 0-100 score with a verdict and the reasons behind it. kind is 'food' or 'drink'."""
    score, reasons, levels = 100, [], {}
    for nutrient, (low, high) in LIMITS[kind].items():
        v = per100.get(nutrient)
        if v is None:
            levels[nutrient] = "unknown"
            continue
        level = "low" if v <= low else "high" if v > high else "medium"
        levels[nutrient] = level
        if level != "low":
            score -= PENALTY[nutrient][level == "high"]
            reasons.append(f"{level}_{nutrient.replace('-', '_')}")
    if all(levels[n] == "unknown" for n in LIMITS[kind]):
        return {"score": None, "verdict": "unknown", "levels": levels, "reasons": ["no_data"]}
    if nova == 4:
        score -= 15
        reasons.append("ultra_processed")
    elif nova == 3:
        score -= 5
        reasons.append("processed")
    if (per100.get("fibre") or 0) >= 6:
        score += 10
        reasons.append("high_fibre")
    if (per100.get("protein") or 0) >= 10:
        score += 5
        reasons.append("good_protein")
    score = max(0, min(100, score))
    verdict = "good" if score >= 70 else "sometimes" if score >= 40 else "treat"
    return {"score": score, "verdict": verdict, "levels": levels, "reasons": reasons}


def to_food(code: str, p: dict) -> dict:
    n = p.get("nutriments") or {}
    kcal = _num(n.get("energy-kcal_100g"))
    if kcal is None and _num(n.get("energy_100g")) is not None:
        kcal = _num(n["energy_100g"]) / 4.184  # energy_100g is kJ
    if kcal is None:
        raise NotFound("This product has no nutrition facts on Open Food Facts yet.")
    serving = _num(p.get("serving_quantity"))
    name = " ".join(x for x in [(p.get("brands") or "").split(",")[0].strip(), (p.get("product_name") or "").strip()] if x) or code
    per100 = {"kcal": round(kcal, 1), "protein": _num(n.get("proteins_100g")) or 0.0,
              "carbs": _num(n.get("carbohydrates_100g")) or 0.0, "fat": _num(n.get("fat_100g")) or 0.0,
              "fibre": _num(n.get("fiber_100g")) or 0.0}
    detail = {"fat": _num(n.get("fat_100g")), "saturated-fat": _num(n.get("saturated-fat_100g")),
              "sugars": _num(n.get("sugars_100g")), "salt": _num(n.get("salt_100g")),
              "fibre": _num(n.get("fiber_100g")), "protein": _num(n.get("proteins_100g"))}
    cats = p.get("categories_tags") or []
    kind = "drink" if any(c in ("en:beverages", "en:drinks") for c in cats) else "food"
    nova = p.get("nova_group")
    nova = int(nova) if str(nova).isdigit() else None
    additives = [a.split(":", 1)[-1] for a in p.get("additives_tags") or []]
    grade = (p.get("nutriscore_grade") or "").lower()
    return {
        "id": f"off:{code}", "code": code, "name": name, "name_te": "", "source": "Open Food Facts",
        "unit": "serving" if serving else "100 g", "unit_g": serving or 100.0, "per100": per100,
        "approx_of": None, "note": None, "serving_size": p.get("serving_size"), "quantity": p.get("quantity"),
        "tags": _tags(p),
        "product": {
            "image": p.get("image_front_small_url"),
            "ingredients": (p.get("ingredients_text_en") or p.get("ingredients_text") or "").strip()[:2000] or None,
            "traces": sorted({OFF_ALLERGENS[t] for t in p.get("traces_tags") or [] if t in OFF_ALLERGENS}),
            "additives": [{"code": a.upper(), "name": ADDITIVES.get(a)} for a in additives[:30]],
            "palm_oil": "en:palm-oil" in (p.get("ingredients_analysis_tags") or []),
            "nutriscore": grade if grade in ("a", "b", "c", "d", "e") else None,
            "nova": nova, "kind": kind, "per100_detail": detail,
            "rating": rate(detail, kind, nova),
        },
        "cache_version": CACHE_VERSION,
    }


def _client(client: httpx.Client | None) -> httpx.Client:
    return client or httpx.Client(timeout=8, headers=HEADERS)


def lookup(conn: sqlite3.Connection, code: str, client: httpx.Client | None = None) -> dict:
    row = conn.execute("SELECT payload FROM barcode_cache WHERE code = ?", (code,)).fetchone()
    if row:
        cached = json.loads(row["payload"])
        if cached.get("cache_version") == CACHE_VERSION:
            return cached
    r = _client(client).get(URL.format(code=code), params={"fields": FIELDS})
    if r.status_code == 404 or (r.status_code == 200 and r.json().get("status") == 0):
        raise NotFound("No product with this barcode on Open Food Facts. Search by name, or type the meal instead.")
    r.raise_for_status()
    food = to_food(code, r.json()["product"])
    conn.execute("INSERT INTO barcode_cache (code, payload) VALUES (?, ?) ON CONFLICT (code) DO UPDATE SET payload = excluded.payload",
                 (code, json.dumps(food)))
    return food


def search(query: str, client: httpx.Client | None = None, limit: int = 12) -> list[dict]:
    """Packaged products by name: code, name, brand, image and Nutri-Score, for picking one to analyse."""
    r = _client(client).get(SEARCH_URL, params={"q": query, "page_size": limit,
                                                "fields": "code,product_name,brands,nutriscore_grade,image_front_small_url"})
    r.raise_for_status()
    out = []
    for h in r.json().get("hits") or []:
        code, name = str(h.get("code") or ""), (h.get("product_name") or "").strip()
        if not (valid(code) and name):
            continue
        brands = h.get("brands") or []
        brand = (brands[0] if isinstance(brands, list) and brands else str(brands or "")).split(":", 1)[-1]
        grade = (h.get("nutriscore_grade") or "").lower()
        out.append({"code": code, "name": name[:120], "brand": brand[:60] or None,
                    "nutriscore": grade if grade in ("a", "b", "c", "d", "e") else None,
                    "image": h.get("image_front_small_url")})
    return out
