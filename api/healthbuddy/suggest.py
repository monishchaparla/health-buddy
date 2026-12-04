"""What to eat next: familiar dishes that fit what is left of a member's day, their allergies and their diet.

Plain ranking in code over the curated dishes, no AI: close the protein gap first, keep within the calories left,
prefer fibre, and never offer a dish that clashes with the member's allergies or diet.
"""

from __future__ import annotations

from healthbuddy import conditions as cond
from healthbuddy import foods, tags

# Curated dishes that make sense on their own at each meal (condiments, sweets and fried snacks are left out).
SLOTS = {
    "breakfast": ["idli", "pesarattu", "plain_dosa", "upma", "vegetable_upma", "poha", "pongal", "uttapam", "oats",
                  "egg_boiled", "omelette", "egg_bhurji", "sprouts", "chapati", "khaman_dhokla", "milk", "banana"],
    "lunch": ["rice", "curd_rice", "chapati", "pappu", "palak_dal", "moong_dal", "sambar", "rasam", "chana_dal",
              "mixed_veg_curry", "beans_curry", "cabbage_curry", "bhindi_fry", "palak_paneer", "paneer_curry",
              "egg_curry", "chicken_curry", "fish_curry", "veg_pulao", "raita", "curd", "cucumber"],
    "snack": ["sprouts", "buttermilk", "curd", "banana", "apple", "guava", "papaya", "orange", "pomegranate",
              "roasted_chana", "peanuts", "almonds", "murmura", "coconut_water", "egg_boiled", "khaman_dhokla"],
}
SLOTS["dinner"] = SLOTS["lunch"]


def next_slot(eaten_slots: set[str], hour: int) -> str:
    for slot, until in (("breakfast", 11), ("lunch", 16), ("snack", 19), ("dinner", 24)):
        if hour < until and slot not in eaten_slots:
            return slot
    return "snack"


def suggest(member: dict, targets: dict, totals: dict, slot: str, limit: int = 5) -> dict:
    allergies, diet = tags.parse_list(member.get("allergies")), member.get("diet") or "any"
    conds = cond.parse_list(member.get("conditions"))
    skip = cond.avoid_ids(conds)
    kcal_left = (targets["kcal"] - totals["kcal"]) if targets.get("kcal") else None
    protein_left = (targets["protein_g"] - totals["protein"]) if targets.get("protein_g") else None
    focus = "protein" if protein_left is not None and protein_left >= 15 else "fibre" if totals["fibre"] < 20 else "balanced"
    if "kidney" in conds and focus == "protein":
        focus = "balanced"  # protein is set by the doctor with kidney disease; don't push it up
    if "anaemia" in conds:
        focus = "iron" if focus != "protein" else focus
    picks = []
    for fid in SLOTS.get(slot, SLOTS["lunch"]):
        f = foods.get(fid)
        if f is None or fid in skip or tags.conflicts(tags.tag(f), allergies, diet):
            continue
        serving = {k: f["per100"][k] * f["unit_g"] / 100 for k in ("kcal", "protein", "fibre")}
        if kcal_left is not None and serving["kcal"] > max(kcal_left, 0) + 50:
            continue  # one serving would go well past the day's target
        density = serving["protein"] / max(serving["kcal"], 1) * 100  # g protein per 100 kcal
        score = {"protein": density * 3 + serving["fibre"], "fibre": serving["fibre"] * 2 + density,
                 "balanced": density + serving["fibre"], "iron": density + serving["fibre"]}[focus]
        if fid in cond.IRON_RICH and "anaemia" in conds:
            score += 6
        if conds and {"diabetes", "pcos"} & set(conds):
            score += serving["fibre"]  # fibre slows the rise in blood sugar
        picks.append((score, f, serving))
    picks.sort(key=lambda p: (-p[0], p[1]["name"]))
    return {
        "slot": slot, "focus": focus,
        "kcal_left": round(kcal_left) if kcal_left is not None else None,
        "protein_left": round(protein_left) if protein_left is not None else None,
        "items": [{"id": f["id"], "name": f["name"], "name_te": f["name_te"], "unit": f["unit"], "unit_g": f["unit_g"],
                   "kcal": round(s["kcal"]), "protein": round(s["protein"], 1), "fibre": round(s["fibre"], 1)}
                  for _, f, s in picks[:limit]],
    }


# Treats: what people crave, and swaps that satisfy the same craving for fewer calories (curated, from the food list).
CRAVINGS = {
    "sweet": {"from": ["gulab_jamun", "semiya_payasam", "kesari", "besan_laddu", "indb:ASC304"],
              "to": ["rasgulla", "dates", "mango", "banana", "pomegranate", "grapes", "papaya", "indb:BFP413", "peanut_chikki"]},
    "savoury": {"from": ["samosa", "pakoda", "bonda", "masala_vada", "indb:OSR119"],
                "to": ["khaman_dhokla", "sprouts", "murmura", "indb:OSR102", "peanuts", "idli", "indb:ASC080"]},
    "drink": {"from": ["sweet_lassi", "indb:ASC015"],
              "to": ["buttermilk", "coconut_water", "tea", "black_coffee", "coffee"]},
}


def treats(member: dict, targets: dict, totals: dict, craving: str) -> dict:
    """Guilt-free treats: swaps for a craving that fit what is left of the day, plus how much of the real thing fits."""
    allergies, diet = tags.parse_list(member.get("allergies")), member.get("diet") or "any"
    conds = cond.parse_list(member.get("conditions"))
    skip = cond.avoid_ids(conds)
    kcal_left = (targets["kcal"] - totals["kcal"]) if targets.get("kcal") else None

    def ok(fid):
        f = foods.get(fid)
        return f if f and fid not in skip and not tags.conflicts(tags.tag(f), allergies, diet) else None

    def card(f, share=1.0):
        kcal = f["per100"]["kcal"] * f["unit_g"] / 100 * share
        return {"id": f["id"], "name": f["name"], "name_te": f["name_te"], "unit": f["unit"], "share": share,
                "kcal": round(kcal), "fits": kcal_left is None or kcal <= max(kcal_left, 0)}

    group = CRAVINGS.get(craving, CRAVINGS["sweet"])
    originals = [f for fid in group["from"] if (f := ok(fid))]
    swaps = sorted((card(f) for fid in group["to"] if (f := ok(fid))), key=lambda c: c["kcal"])
    real = []
    for f in originals[:3]:  # the real thing, in a portion that still fits
        full = card(f)
        share = 1.0 if full["fits"] else 0.5 if kcal_left and full["kcal"] / 2 <= kcal_left else None
        if share:
            real.append(card(f, share))
    avg = sum(card(f)["kcal"] for f in originals) / len(originals) if originals else 0
    return {"craving": craving, "kcal_left": round(kcal_left) if kcal_left is not None else None,
            "swaps": [{**c, "saves": max(0, round(avg - c["kcal"]))} for c in swaps[:6]],
            "real_thing": real, "sugar_note": craving == "sweet" and bool({"diabetes", "pcos"} & set(conds))}
