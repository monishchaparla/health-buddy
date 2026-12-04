"""Food guidance for health conditions a doctor has already diagnosed. General, conservative, never a treatment.

Rules follow ICMR-NIN "Dietary Guidelines for Indians" (2024): limit added sugar and refined grains with
diabetes and PCOS; keep salt under 5 g a day with high blood pressure; limit saturated fat and fried food with high
cholesterol and fatty liver; eat iron-rich foods with vitamin C for anaemia. Kidney disease needs a diet set by a
doctor (protein, salt, potassium and fluids are individual), so the app only stops nudging protein and water up.
"""

from __future__ import annotations

CONDITIONS = ("diabetes", "high_bp", "high_cholesterol", "anaemia", "pcos", "fatty_liver", "thyroid", "kidney")

# Product traffic lights (off.rate levels) that matter for each condition, and the level that triggers a warning.
PRODUCT_WATCH = {
    "diabetes": {"sugars": ("medium", "high")}, "pcos": {"sugars": ("medium", "high")},
    "high_bp": {"salt": ("medium", "high")}, "kidney": {"salt": ("medium", "high")},
    "high_cholesterol": {"saturated-fat": ("high",), "fat": ("high",)},
    "fatty_liver": {"saturated-fat": ("high",), "sugars": ("high",)},
}

# Curated dishes to leave out of suggestions for a condition (salty pickles and podis, sweets, refined snacks).
AVOID = {
    "high_bp": {"avakaya", "gongura_pachadi", "gunpowder", "tamarind_chutney"},
    "kidney": {"avakaya", "gongura_pachadi", "gunpowder"},
    "diabetes": {"sugar", "gulab_jamun", "semiya_payasam", "kesari", "besan_laddu", "rasgulla", "sweet_lassi",
                 "cornflakes", "white_bread"},
    "pcos": {"sugar", "gulab_jamun", "semiya_payasam", "kesari", "besan_laddu", "sweet_lassi", "white_bread"},
    "high_cholesterol": {"ghee", "butter", "poori", "samosa", "pakoda", "vada", "bonda", "masala_vada"},
    "fatty_liver": {"ghee", "butter", "poori", "samosa", "pakoda", "sugar", "gulab_jamun", "sweet_lassi"},
}
# Iron-rich curated dishes, boosted for anaemia (leafy greens, pulses, ragi, dates, eggs, meat).
IRON_RICH = {"palak_dal", "palak_paneer", "palak_aloo", "sprouts", "chana_dal", "dates", "egg_boiled", "egg_bhurji",
             "omelette", "mutton_curry", "chicken_curry", "pesarattu", "moong_dal", "guava", "pomegranate"}


def parse_list(raw: str | None) -> list[str]:
    return [c for c in (raw or "").split(",") if c in CONDITIONS]


def product_warnings(levels: dict, conditions: list[str]) -> list[str]:
    """['diabetes:sugars', ...]: which of this member's conditions the product's traffic lights clash with."""
    out = []
    for c in conditions:
        for nutrient, bad in PRODUCT_WATCH.get(c, {}).items():
            if levels.get(nutrient) in bad:
                out.append(f"{c}:{nutrient}")
    return out


def avoid_ids(conditions: list[str]) -> set[str]:
    return set().union(*(AVOID.get(c, set()) for c in conditions)) if conditions else set()


def water_glasses(member: dict, minor: bool, conditions: list[str]) -> int | None:
    """Daily drinking water in 250 ml glasses: EFSA adequate intake from drinks (about 1.6 L women, 2.0 L men,
    1.2 to 1.6 L for children). None for kidney disease, where fluids are set by the doctor."""
    if "kidney" in conditions:
        return None
    if minor:
        return 6
    return 8 if member.get("sex") == "male" else 7
