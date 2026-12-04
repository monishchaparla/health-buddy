"""Grocery basket for a budget: staples that cover a family's week or month, safe for everyone's allergies.

How it works (all in code, no AI):
- How much the family needs: ICMR-NIN "My Plate for the Day" (2024) amounts per person per day for a 2,000 kcal
  diet (raw cereals 250 g, pulses/eggs/meat 85 g, milk/curd 300 ml, vegetables 400 g, fruit 100 g, nuts/seeds
  35 g, oil 27 g), scaled by each member's calorie target (children and members without a target use a
  default by age group).
- Which items: a hand-made list of everyday staples with typical pack prices (set by hand in December 2026 from
  common Indian retail prices; real prices vary by city and store, the UI says so) and nutrients per 100 g from
  USDA FoodData Central SR Legacy (public domain). Live prices come separately, from a web search (prices.py).
- Allergies: any item with an allergen a selected member avoids is left out for the whole household (shared
  kitchen). Diet: an item is left out when it suits nobody selected, and marked "not for X" otherwise.
- Fitting the budget: each food group picks its cheapest items for its key nutrient (energy for cereals,
  protein for pulses and dairy). Over budget, the least essential groups shrink first; the plan says how much of
  the family's need it covers.
"""

from __future__ import annotations

import math

from healthbuddy import tags

# id: (name, name_te, group, pack_g, pack_label, typical_price_inr, per100 (kcal, protein, fibre), allergens, kind, jain_ok)
CATALOGUE: dict[str, tuple] = {
    "rice_5kg": ("Sona masoori rice", "సోనా మసూరి బియ్యం", "cereal", 5000, "5 kg", 360, (360, 6.6, 1.0), (), "veg", True),
    "atta_5kg": ("Whole wheat atta", "గోధుమ పిండి", "cereal", 5000, "5 kg", 280, (340, 13.2, 10.7), ("gluten",), "veg", True),
    "ragi_1kg": ("Ragi flour", "రాగి పిండి", "cereal", 1000, "1 kg", 90, (328, 7.3, 11.5), (), "veg", True),
    "jowar_1kg": ("Jowar flour", "జొన్న పిండి", "cereal", 1000, "1 kg", 70, (329, 10.6, 6.7), (), "veg", True),
    "poha_1kg": ("Poha (flattened rice)", "అటుకులు", "cereal", 1000, "1 kg", 80, (346, 6.6, 2.5), (), "veg", True),
    "oats_1kg": ("Rolled oats", "ఓట్స్", "cereal", 1000, "1 kg", 190, (379, 13.2, 10.1), ("gluten",), "veg", True),
    "rava_1kg": ("Bombay rava (semolina)", "బొంబాయి రవ్వ", "cereal", 1000, "1 kg", 70, (360, 12.7, 3.9), ("gluten",), "veg", True),
    "toor_1kg": ("Toor dal", "కంది పప్పు", "protein", 1000, "1 kg", 160, (343, 21.7, 15.0), (), "veg", True),
    "moong_1kg": ("Moong dal", "పెసర పప్పు", "protein", 1000, "1 kg", 140, (347, 23.9, 16.3), (), "veg", True),
    "masoor_1kg": ("Masoor dal", "మసూర్ పప్పు", "protein", 1000, "1 kg", 110, (352, 24.6, 10.7), (), "veg", True),
    "chana_dal_1kg": ("Chana dal", "శనగ పప్పు", "protein", 1000, "1 kg", 100, (364, 19.3, 17.4), (), "veg", True),
    "rajma_1kg": ("Rajma", "రాజ్మా", "protein", 1000, "1 kg", 160, (333, 23.6, 24.9), (), "veg", True),
    "soya_200g": ("Soya chunks", "సోయా చంక్స్", "protein", 200, "200 g", 50, (345, 52.0, 13.0), ("soy",), "veg", True),
    "eggs_30": ("Eggs", "గుడ్లు", "protein", 1500, "30 eggs", 210, (143, 12.6, 0.0), ("egg",), "egg", True),
    "chicken_1kg": ("Chicken (curry cut)", "చికెన్", "protein", 1000, "1 kg", 260, (143, 18.0, 0.0), (), "nonveg", False),
    "fish_1kg": ("Rohu fish", "రోహు చేప", "protein", 1000, "1 kg", 220, (97, 16.8, 0.0), ("fish",), "nonveg", False),
    "milk_1l": ("Toned milk", "పాలు", "dairy", 1000, "1 litre", 56, (58, 3.1, 0.0), ("milk",), "veg", True),
    "curd_1kg": ("Curd", "పెరుగు", "dairy", 1000, "1 kg", 100, (61, 3.5, 0.0), ("milk",), "veg", True),
    "paneer_200g": ("Paneer", "పనీర్", "dairy", 200, "200 g", 90, (265, 18.3, 0.0), ("milk",), "veg", True),
    "onion_1kg": ("Onions", "ఉల్లిపాయలు", "veg", 1000, "1 kg", 40, (40, 1.1, 1.7), (), "veg", False),
    "tomato_1kg": ("Tomatoes", "టమాటాలు", "veg", 1000, "1 kg", 40, (18, 0.9, 1.2), (), "veg", True),
    "potato_1kg": ("Potatoes", "బంగాళాదుంపలు", "veg", 1000, "1 kg", 35, (77, 2.0, 2.2), (), "veg", False),
    "spinach_250g": ("Spinach (palak)", "పాలకూర", "veg", 250, "250 g bunch", 20, (23, 2.9, 2.2), (), "veg", True),
    "cabbage_1kg": ("Cabbage", "క్యాబేజీ", "veg", 1000, "1 kg", 35, (25, 1.3, 2.5), (), "veg", True),
    "beans_500g": ("French beans", "బీన్స్", "veg", 500, "500 g", 40, (31, 1.8, 2.7), (), "veg", True),
    "bhindi_500g": ("Bhindi (okra)", "బెండకాయలు", "veg", 500, "500 g", 35, (33, 1.9, 3.2), (), "veg", True),
    "carrot_1kg": ("Carrots", "క్యారెట్లు", "veg", 1000, "1 kg", 60, (41, 0.9, 2.8), (), "veg", False),
    "brinjal_1kg": ("Brinjal", "వంకాయలు", "veg", 1000, "1 kg", 45, (25, 1.0, 3.0), (), "veg", True),
    "banana_12": ("Bananas", "అరటిపండ్లు", "fruit", 1200, "12 bananas", 60, (89, 1.1, 2.6), (), "veg", True),
    "guava_1kg": ("Guava", "జామపండ్లు", "fruit", 1000, "1 kg", 80, (68, 2.6, 5.4), (), "veg", True),
    "papaya_1kg": ("Papaya", "బొప్పాయి", "fruit", 1000, "1 kg", 50, (43, 0.5, 1.7), (), "veg", True),
    "apple_1kg": ("Apples", "ఆపిల్స్", "fruit", 1000, "1 kg", 180, (52, 0.3, 2.4), (), "veg", True),
    "peanuts_500g": ("Peanuts", "వేరుశెనగలు", "nuts", 500, "500 g", 80, (567, 25.8, 8.5), ("peanut",), "veg", True),
    "sesame_250g": ("Sesame seeds", "నువ్వులు", "nuts", 250, "250 g", 60, (573, 17.7, 11.8), ("sesame",), "veg", True),
    "almonds_250g": ("Almonds", "బాదం", "nuts", 250, "250 g", 250, (579, 21.2, 12.5), ("tree_nut",), "veg", True),
    "flax_250g": ("Flax seeds", "అవిసె గింజలు", "nuts", 250, "250 g", 60, (534, 18.3, 27.3), (), "veg", True),
    "groundnut_oil_1l": ("Groundnut oil", "వేరుశెనగ నూనె", "oil", 910, "1 litre", 190, (884, 0.0, 0.0), ("peanut",), "veg", True),
    "sunflower_oil_1l": ("Sunflower oil", "సన్‌ఫ్లవర్ నూనె", "oil", 910, "1 litre", 150, (884, 0.0, 0.0), (), "veg", True),
    "rice_bran_oil_1l": ("Rice bran oil", "రైస్ బ్రాన్ నూనె", "oil", 910, "1 litre", 160, (884, 0.0, 0.0), (), "veg", True),
}
PRICES_AS_OF = "December 2026"

# ICMR-NIN My Plate for the Day (2024): grams per person per day at 2,000 kcal, in priority order.
PLATE_G = {"cereal": 250, "protein": 85, "veg": 400, "dairy": 300, "fruit": 100, "nuts": 35, "oil": 27}
# How far each group may shrink to fit a budget (share of the need kept at minimum).
FLOOR_SHARE = {"cereal": 1.0, "protein": 0.7, "veg": 0.6, "oil": 0.8, "dairy": 0.3, "fruit": 0.3, "nuts": 0.0}
VARIETY = {"cereal": 2, "protein": 3, "veg": 5, "dairy": 2, "fruit": 2, "nuts": 1, "oil": 1}


def default_kcal(member: dict) -> int:
    t = member.get("targets") or {}
    if t.get("kcal"):
        return t["kcal"]
    return 1600 if member.get("is_minor") else 2000


def item_tags(item: tuple) -> dict:
    return {"allergens": list(item[7]), "kind": item[8], "jain_ok": item[9]}


def _cost_key(item: tuple, group: str) -> float:
    """Price per unit of what the group is for: energy for cereals, nuts and oil, protein for pulses and dairy."""
    kcal, protein, _ = item[6]
    grams_per_rupee = item[3] / item[5]
    if group in ("protein", "dairy"):
        return 1 / max(grams_per_rupee * protein / 100, 1e-6)
    if group in ("cereal", "nuts", "oil"):
        return 1 / max(grams_per_rupee * kcal / 100, 1e-6)
    return item[5] / item[3]  # vegetables and fruit: price per gram, variety matters more than nutrients


def plan(members: list[dict], people_extra: int, days: int, budget: int) -> dict:
    """members: member_out dicts (with allergies, diet, targets). people_extra: more people without a profile."""
    allergies = sorted({a for m in members for a in m.get("allergies") or []})
    diets = [(m["name"], m.get("diet") or "any") for m in members] + [("", "any")] * people_extra
    scale = sum(default_kcal(m) for m in members) / 2000 + people_extra
    left_out, candidates = [], {g: [] for g in PLATE_G}
    for iid, item in CATALOGUE.items():
        t = item_tags(item)
        clash = [a for a in t["allergens"] if a in allergies]
        if clash:
            left_out.append({"id": iid, "name": item[0], "reason": "allergy", "allergens": clash})
            continue
        not_for = [name for name, diet in diets if "diet" in tags.conflicts(t, [], diet)]
        if diets and len(not_for) == len(diets):
            left_out.append({"id": iid, "name": item[0], "reason": "diet", "allergens": []})
            continue
        candidates[item[2]].append((iid, item, [n for n in not_for if n]))
    for g in candidates:
        candidates[g].sort(key=lambda c: _cost_key(c[1], g))

    def build(shares: dict[str, float], variety: dict[str, int] = VARIETY) -> list[dict]:
        lines = []
        for g, per_day in PLATE_G.items():
            need = per_day * scale * days * shares[g]
            picks = candidates[g][:variety[g]]
            if not picks or need <= 0:
                continue
            for iid, item, not_for in picks:
                grams = need / len(picks)
                packs = max(1, math.ceil(grams / item[3] - 0.15))  # round down a little: a pack 15% short is fine
                lines.append({"id": iid, "name": item[0], "name_te": item[1], "group": g, "packs": packs,
                              "pack": item[4], "price": item[5], "total": packs * item[5], "grams": packs * item[3],
                              "not_for": not_for, "tags": item_tags(item)})
        return lines

    shares = {g: 1.0 for g in PLATE_G}
    lines = build(shares)
    # Over budget: shrink the least essential groups first, in 10% steps, down to each group's floor.
    for g in reversed(list(PLATE_G)):
        while sum(x["total"] for x in lines) > budget and shares[g] - 0.1 >= FLOOR_SHARE[g] - 1e-9:
            shares[g] = round(shares[g] - 0.1, 2)
            lines = build(shares)
    # Still over: fewer, cheaper items per group instead of variety, one group at a time.
    variety = dict(VARIETY)
    for g in VARIETY:
        if sum(x["total"] for x in lines) <= budget:
            break
        variety[g] = 1
        lines = build(shares, variety)
    total = sum(x["total"] for x in lines)
    need_kcal = 2000 * scale * days
    need_protein = sum(((m.get("targets") or {}).get("protein_g") or 50) for m in members) * days + 50 * people_extra * days
    got_kcal = sum(CATALOGUE[x["id"]][6][0] * x["grams"] / 100 for x in lines)
    got_protein = sum(CATALOGUE[x["id"]][6][1] * x["grams"] / 100 for x in lines)
    return {
        "days": days, "budget": budget, "total": total, "within_budget": total <= budget,
        "people": len(members) + people_extra, "avoids": allergies, "prices_as_of": PRICES_AS_OF,
        "coverage": {"kcal": round(min(got_kcal / need_kcal, 2) * 100) if need_kcal else 0,
                     "protein": round(min(got_protein / need_protein, 2) * 100) if need_protein else 0},
        "shrunk": [g for g, s in shares.items() if s < 1],
        "items": lines, "left_out": left_out,
    }
