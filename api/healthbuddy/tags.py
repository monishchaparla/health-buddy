"""Allergen and diet tags for foods, so logging and suggestions can respect each member's allergies and diet.

Curated dishes (data/food_aliases.csv and the USDA basics) are tagged by hand below from their usual home recipe.
Every other INDB recipe is tagged by keywords in its name. Both are "likely contains", not a lab label: the UI says
so, and packaged food uses the allergens declared on Open Food Facts instead.
"""

from __future__ import annotations

import re

ALLERGENS = ("peanut", "tree_nut", "milk", "egg", "gluten", "soy", "fish", "shellfish", "sesame")
DIETS = ("any", "vegetarian", "eggetarian", "vegan", "jain")

# key -> (allergens, kind, jain_ok). kind: veg | egg | nonveg. jain_ok is False for onion, garlic, potato, root vegetables.
_V, _E, _N = "veg", "egg", "nonveg"
CURATED: dict[str, tuple[tuple[str, ...], str, bool]] = {
    "idli": ((), _V, True), "rava_idli": (("gluten", "milk"), _V, True), "plain_dosa": ((), _V, True),
    "masala_dosa": ((), _V, False), "rava_dosa": (("gluten",), _V, False), "pesarattu": ((), _V, False),
    "uttapam": ((), _V, True), "onion_uttapam": ((), _V, False), "appam": ((), _V, True),
    "upma": (("gluten",), _V, False), "semiya_upma": (("gluten",), _V, False), "vegetable_upma": (("gluten",), _V, False),
    "poha": (("peanut",), _V, False), "pongal": (("milk", "tree_nut"), _V, True), "rice": ((), _V, True),
    "curd_rice": (("milk",), _V, True), "lemon_rice": (("peanut",), _V, True), "pulihora": (("peanut", "sesame"), _V, True),
    "veg_pulao": (("milk",), _V, False), "jeera_rice": (("milk",), _V, True), "veg_biryani": (("milk",), _V, False),
    "mutton_biryani": (("milk",), _N, False), "chicken_biryani": (("milk",), _N, False),
    "chapati": (("gluten",), _V, True), "paratha": (("gluten", "milk"), _V, True), "aloo_paratha": (("gluten", "milk"), _V, False),
    "naan": (("gluten", "milk"), _V, True), "poori": (("gluten",), _V, True),
    "sambar": ((), _V, False), "rasam": ((), _V, False), "pappu": ((), _V, False), "moong_dal": ((), _V, False),
    "dal": ((), _V, False), "palak_dal": ((), _V, False), "chana_dal": ((), _V, False), "dal_makhani": (("milk",), _V, False),
    "coconut_chutney": ((), _V, True), "peanut_chutney": (("peanut",), _V, False), "tomato_chutney": ((), _V, False),
    "coriander_chutney": ((), _V, False), "gongura_pachadi": ((), _V, False), "tamarind_chutney": ((), _V, True),
    "gunpowder": (("sesame",), _V, False), "avakaya": (("sesame",), _V, False),
    "vada": ((), _V, False), "masala_vada": ((), _V, False), "bonda": ((), _V, False), "samosa": (("gluten",), _V, False),
    "pakoda": ((), _V, False), "dahi_vada": (("milk",), _V, False),
    "egg_boiled": (("egg",), _E, True), "omelette": (("egg",), _E, False), "egg_fried": (("egg",), _E, True),
    "egg_bhurji": (("egg",), _E, False), "egg_curry": (("egg",), _E, False),
    "chicken_curry": ((), _N, False), "chilli_chicken": (("soy", "gluten"), _N, False), "tandoori_chicken": (("milk",), _N, False),
    "chicken_breast": ((), _N, True), "mutton_curry": ((), _N, False), "fish_curry": (("fish",), _N, False),
    "prawn_curry": (("shellfish",), _N, False),
    "paneer_curry": (("milk",), _V, False), "palak_paneer": (("milk",), _V, False), "matar_paneer": (("milk",), _V, False),
    "kadai_paneer": (("milk",), _V, False), "aloo_curry": ((), _V, False), "aloo_gobi": ((), _V, False),
    "bhindi_fry": ((), _V, False), "brinjal_curry": (("peanut", "sesame"), _V, False), "baingan_bharta": ((), _V, False),
    "cabbage_curry": ((), _V, False), "beans_curry": ((), _V, False), "mixed_veg_curry": ((), _V, False),
    "palak_aloo": ((), _V, False), "raita": (("milk",), _V, True), "curd": (("milk",), _V, True),
    "buttermilk": (("milk",), _V, True), "sweet_lassi": (("milk",), _V, True), "milk": (("milk",), _V, True),
    "tea": (("milk",), _V, True), "coffee": (("milk",), _V, True), "black_tea": ((), _V, True), "black_coffee": ((), _V, True),
    "banana": ((), _V, True), "apple": ((), _V, True), "mango": ((), _V, True), "guava": ((), _V, True),
    "papaya": ((), _V, True), "orange": ((), _V, True), "watermelon": ((), _V, True), "pomegranate": ((), _V, True),
    "grapes": ((), _V, True), "sapota": ((), _V, True), "dates": ((), _V, True), "coconut_water": ((), _V, True),
    "peanuts": (("peanut",), _V, False), "almonds": (("tree_nut",), _V, True), "cashews": (("tree_nut",), _V, True),
    "cucumber": ((), _V, True), "carrot": ((), _V, False), "tomato": ((), _V, True),
    "white_bread": (("gluten",), _V, True), "brown_bread": (("gluten",), _V, True), "oats": (("gluten",), _V, True),
    "ghee": (("milk",), _V, True), "butter": (("milk",), _V, True), "sugar": ((), _V, True), "honey": ((), _V, True),
    "semiya_payasam": (("milk", "gluten", "tree_nut"), _V, True), "kesari": (("gluten", "milk", "tree_nut"), _V, True),
    "besan_laddu": (("milk", "tree_nut"), _V, True), "gulab_jamun": (("milk", "gluten"), _V, True),
    "rasgulla": (("milk",), _V, True), "peanut_chikki": (("peanut",), _V, True), "murmura": ((), _V, True),
    "cornflakes": (("milk",), _V, True), "sprouts": ((), _V, False), "khaman_dhokla": ((), _V, True),
    "pav_bhaji": (("gluten", "milk"), _V, False),
    # USDA basics with ids not in the alias list
    "white_rice_cooked": ((), _V, True), "buttermilk_cultured": (("milk",), _V, True),
}
NOT_VEGAN = {"milk", "egg"}

_KEYWORDS = {
    "peanut": r"peanut|groundnut|palli|verusenaga|chikki",
    "tree_nut": r"cashew|kaju|almond|badam|pista|pistachio|walnut|akhrot",
    "milk": r"milk|paneer|curd|dahi|yogh?urt|ghee|butter|cheese|cream|khoa|khoya|kheer|payasam|raita|lassi|"
            r"chaas|malai|rabri|kulfi|custard|shrikhand|basundi|rasmalai|rasgulla|"
            r"sandesh|barfi|burfi|peda|halwa|makhani|korma",
    "egg": r"egg|omelette|omelet|anda\b|mayonnaise|cake|meringue",
    "gluten": r"wheat|atta|maida|chapati|roti|phulka|paratha|parantha|puri\b|poori|naan|kulcha|bhatura|bread|"
              r"\bbun|\bpav\b|rava|rawa|suji|sooji|semolina|semiya|vermicelli|sevai|noodle|pasta|macaroni|"
              r"biscuit|cookie|cake|pizza|burger|sandwich|dalia|daliya|samosa|kachori|mathri|barley|oats",
    "soy": r"\bsoy|soya|tofu",
    "fish": r"\bfish|machli|machhi|chepa|pomfret|rohu|salmon|tuna|sardine|mackerel|hilsa|surmai",
    "shellfish": r"prawn|shrimp|crab|lobster|royyalu|jhinga",
    "sesame": r"sesame|\btil\b|gingelly|nuvvu|ellu\b",
}
_NONVEG = (r"chicken|mutton|lamb|goat|meat|keema|kheema|beef|pork|\bfish|prawn|shrimp|crab|lobster|kodi|mamsam|"
           r"machli|machhi|pomfret|rohu|salmon|tuna|sardine|mackerel|hilsa|liver|kebab|seekh|tikka")
_EGG = r"egg|omelette|omelet|anda\b"
_NOT_JAIN = r"onion|garlic|potato|aloo|carrot|beetroot|radish|mooli|ginger|\byam\b|arbi|turnip|shalgam"
_FALSE_MILK = r"coconut milk|almond milk|soy milk|soya milk|peanut butter|cocoa butter|butter ?beans?"


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text) is not None


def tag(food: dict) -> dict:
    """{"allergens": [...], "kind": veg|egg|nonveg|unknown, "jain_ok": bool|None} for a food dict from foods.py or off.py."""
    if food.get("tags"):  # packaged food: allergens declared on Open Food Facts, set in off.to_food
        return food["tags"]
    if food["id"] in CURATED:
        allergens, kind, jain_ok = CURATED[food["id"]]
        return {"allergens": list(allergens), "kind": kind, "jain_ok": jain_ok}
    text = " ".join([food.get("name", ""), food.get("source_ref", ""), *food.get("aliases", [])]).lower()
    milk_text = re.sub(_FALSE_MILK, " ", text)
    allergens = [a for a, p in _KEYWORDS.items() if _has(p, milk_text if a == "milk" else text)]
    kind = "nonveg" if _has(_NONVEG, text) else "egg" if _has(_EGG, text) else "veg"
    return {"allergens": allergens, "kind": kind, "jain_ok": kind == "veg" and not _has(_NOT_JAIN, text)}


def conflicts(food_tags: dict, allergies: list[str], diet: str) -> list[str]:
    """Why this food doesn't suit a member: the allergens they avoid, plus 'diet' when it breaks their diet."""
    out = [a for a in food_tags["allergens"] if a in allergies]
    kind = food_tags["kind"]
    if (diet in ("vegetarian", "vegan", "jain") and kind in ("egg", "nonveg")) or (diet == "eggetarian" and kind == "nonveg"):
        out.append("diet")
    elif diet == "vegan" and NOT_VEGAN & set(food_tags["allergens"]):
        out.append("diet")
    elif diet == "jain" and food_tags.get("jain_ok") is False:
        out.append("diet")
    return out


def parse_list(raw: str | None) -> list[str]:
    return [a for a in (raw or "").split(",") if a in ALLERGENS]
