"""Allergies, diet, BMI, weights, family keys, suggestions, product analysis, grocery basket and prices."""

from datetime import date, timedelta

from conftest import signup

TODAY = date.today()


def me(client):
    return client.get("/members").json()[0]


def adult(client, mid, **kw):
    body = {"name": "Asha", "relation": "self", "sex": "female", "dob": "1990-01-01", "height_cm": 160, "weight_kg": 64,
            "activity": "light", "goal": "maintain", **kw}
    r = client.put(f"/members/{mid}", json=body)
    assert r.status_code == 200, r.text
    return r.json()


# ---------- tags ----------

def test_food_tags_curated_and_keyword():
    from healthbuddy import tags
    assert tags.tag({"id": "peanut_chutney"})["allergens"] == ["peanut"]
    assert tags.tag({"id": "egg_curry"})["kind"] == "egg"
    t = tags.tag({"id": "indb:X", "name": "Paneer butter masala", "aliases": []})
    assert "milk" in t["allergens"] and t["kind"] == "veg"
    assert "milk" not in tags.tag({"id": "indb:Y", "name": "Coconut milk rice", "aliases": []})["allergens"]
    assert tags.tag({"id": "indb:Z", "name": "Chicken tikka", "aliases": []})["kind"] == "nonveg"


def test_conflicts_cover_allergies_and_each_diet():
    from healthbuddy import tags
    curd = tags.tag({"id": "curd"})
    assert tags.conflicts(curd, ["milk"], "any") == ["milk"]
    assert tags.conflicts(curd, [], "vegan") == ["diet"]
    assert tags.conflicts(curd, [], "vegetarian") == []
    assert tags.conflicts(tags.tag({"id": "omelette"}), [], "eggetarian") == []
    assert tags.conflicts(tags.tag({"id": "omelette"}), [], "vegetarian") == ["diet"]
    assert tags.conflicts(tags.tag({"id": "aloo_curry"}), [], "jain") == ["diet"]
    assert tags.conflicts(tags.tag({"id": "chicken_curry"}), [], "eggetarian") == ["diet"]


# ---------- BMI and weights ----------

def test_bmi_uses_asian_indian_bands_and_skips_children():
    from healthbuddy import nutrition
    b = nutrition.bmi({"weight_kg": 64, "height_cm": 160, "dob": "1990-01-01"}, TODAY)
    assert b["value"] == 25.0 and b["band"] == "well_above"  # 25 is the obesity cut-off for Asian Indians
    assert nutrition.bmi({"weight_kg": 58, "height_cm": 160, "dob": "1990-01-01"}, TODAY)["band"] == "healthy"
    assert nutrition.bmi({"weight_kg": 30, "height_cm": 130, "dob": f"{TODAY.year - 9}-01-01"}, TODAY)["band"] is None
    assert nutrition.bmi({"weight_kg": None, "height_cm": 160}, TODAY) is None


def test_weight_log_updates_profile_and_targets(client):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid)
    r = client.post(f"/members/{mid}/weights", json={"on": (TODAY - timedelta(days=7)).isoformat(), "weight_kg": 66})
    assert r.status_code == 201
    assert r.json()["weight_kg"] == 64  # today's weight (from the profile edit) is still the latest
    client.post(f"/members/{mid}/weights", json={"on": TODAY.isoformat(), "weight_kg": 63})
    weights = client.get(f"/members/{mid}/weights").json()
    assert [w["weight_kg"] for w in weights] == [66, 63]
    assert me(client)["weight_kg"] == 63 and me(client)["bmi"]["value"] == 24.6
    future = (TODAY + timedelta(days=1)).isoformat()
    assert client.post(f"/members/{mid}/weights", json={"on": future, "weight_kg": 60}).status_code == 422


def test_allergies_and_diet_flag_logged_items(client):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid, allergies=["peanut"], diet="vegetarian")
    assert me(client)["allergies"] == ["peanut"] and me(client)["diet"] == "vegetarian"
    client.post("/meals", json={"member_id": mid, "eaten_on": TODAY.isoformat(), "slot": "breakfast", "source": "search",
                                "items": [{"food_id": "peanut_chutney", "quantity": 1}, {"food_id": "omelette", "quantity": 1},
                                          {"food_id": "idli", "quantity": 2}]})
    items = client.get(f"/members/{mid}/day?on={TODAY}").json()["meals"][0]["items"]
    assert [i["conflicts"] for i in items] == [["peanut"], ["diet"], []]
    found = client.get(f"/foods/search?q=peanut chutney&member_id={mid}").json()[0]
    assert found["conflicts"] == ["peanut"] and found["tags"]["allergens"] == ["peanut"]


def test_unknown_allergen_rejected(client):
    signup(client)
    mid = me(client)["id"]
    r = client.put(f"/members/{mid}", json={"name": "A", "relation": "self", "allergies": ["kryptonite"]})
    assert r.status_code == 422


# ---------- what to eat next ----------

def test_suggestions_respect_allergies_diet_and_calories(client):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid, allergies=["milk"], diet="vegan")
    out = client.get(f"/members/{mid}/suggest?on={TODAY}&hour=8").json()
    assert out["slot"] == "breakfast" and out["items"]
    from healthbuddy import foods, tags
    for item in out["items"]:
        assert tags.conflicts(tags.tag(foods.get(item["id"])), ["milk"], "vegan") == []
        assert item["kcal"] <= out["kcal_left"] + 50


# ---------- family keys ----------

def _two_accounts(client):
    signup(client, email="asha@example.com")
    asha_key = client.get("/family/links").json()["key"]
    amma = client.post("/members", json={"name": "Amma", "relation": "parent"}).json()["id"]
    client.post("/auth/logout")
    signup(client, email="ravi@example.com", name="Ravi")
    return asha_key, amma


def _login(client, email):
    client.post("/auth/logout")
    assert client.post("/auth/login", json={"email": email, "password": "correct-horse-1"}).status_code == 200


def test_family_key_join_needs_approval_then_shares_both_ways(client):
    key, amma = _two_accounts(client)
    assert len(key) == 9 and key[4] == "-"
    assert client.post("/family/join", json={"key": key.lower().replace("-", " ")}).json()["status"] == "pending"
    assert client.get(f"/members/{amma}/day").status_code == 404  # nothing shared before approval
    _login(client, "asha@example.com")
    req = client.get("/family/links").json()["incoming"][0]
    assert req["name"] == "Ravi"
    assert client.post(f"/family/links/{req['id']}/approve").status_code == 200
    _login(client, "ravi@example.com")
    shared = next(m for m in client.get("/members").json() if m["name"] == "Amma")
    assert shared["shared"] and shared["owner_name"] == "Asha"
    r = client.post("/meals", json={"member_id": amma, "eaten_on": TODAY.isoformat(), "slot": "lunch", "source": "search",
                                    "items": [{"food_id": "rice", "quantity": 1}]})
    assert r.status_code == 201
    assert client.put(f"/members/{amma}", json={"name": "X", "relation": "parent"}).status_code == 404  # only the owner edits
    assert client.delete(f"/members/{amma}").status_code == 404
    _login(client, "asha@example.com")
    assert client.get(f"/members/{amma}/day?on={TODAY}").json()["meals"][0]["logged_by"] == "Ravi"
    assert any(m["name"] == "Ravi" and m["shared"] for m in client.get("/members").json())  # shared both ways
    link = client.get("/family/links").json()["linked"][0]
    assert client.delete(f"/family/links/{link['id']}").status_code == 200
    _login(client, "ravi@example.com")
    assert client.get(f"/members/{amma}/day").status_code == 404  # unlinking ends access


def test_family_join_rejects_own_key_and_limits_guesses(client):
    signup(client)
    key = client.get("/family/links").json()["key"]
    assert client.post("/family/join", json={"key": key}).status_code == 422
    for _ in range(10):  # wrong keys count even though the request fails
        assert client.post("/family/join", json={"key": "ZZZZ-ZZZZ"}).status_code == 404
    assert client.post("/family/join", json={"key": "ZZZZ-ZZZZ"}).status_code == 429


def test_rotating_key_drops_pending_requests(client):
    key, _ = _two_accounts(client)
    client.post("/family/join", json={"key": key})
    _login(client, "asha@example.com")
    new = client.post("/family/key/rotate").json()["key"]
    assert new != key and client.get("/family/links").json()["incoming"] == []


# ---------- limits ----------

def test_ai_text_limit_falls_back_to_rules(client, monkeypatch):
    signup(client)
    from healthbuddy import limits, parse
    monkeypatch.setitem(limits.RULES, "ai_text", (2, 3600))
    monkeypatch.setattr(parse, "parse_text", lambda text: {"engine": "gemini", "model": "m", "items": []})
    assert client.post("/meals/parse-text", json={"text": "idli"}).json()["engine"] == "gemini"
    assert client.post("/meals/parse-text", json={"text": "idli"}).json()["engine"] == "gemini"
    out = client.post("/meals/parse-text", json={"text": "2 idli"}).json()
    assert out["engine"] == "rules" and out["notice"] == "ai_limit" and out["items"][0]["food"]["id"] == "idli"


def test_signup_limited_per_ip(client, monkeypatch):
    from healthbuddy import limits
    monkeypatch.setitem(limits.RULES, "signup_ip", (2, 3600))
    signup(client, email="a1@example.com")
    signup(client, email="a2@example.com")
    r = client.post("/auth/signup", json={"email": "a3@example.com", "password": "long-enough-1", "name": "A", "consent": True})
    assert r.status_code == 429


# ---------- product analysis ----------

SPREAD = {"product_name": "Hazelnut spread", "brands": "Brand", "nova_group": 4, "nutriscore_grade": "e",
          "allergens_tags": ["en:milk", "en:nuts", "en:soybeans"], "traces_tags": ["en:peanuts"],
          "additives_tags": ["en:e322"], "ingredients_analysis_tags": ["en:palm-oil", "en:vegetarian"],
          "ingredients_text_en": "sugar, palm oil, hazelnuts", "categories_tags": ["en:spreads"],
          "nutriments": {"energy-kcal_100g": 539, "fat_100g": 30.9, "saturated-fat_100g": 10.6, "sugars_100g": 56.3,
                         "salt_100g": 0.107, "proteins_100g": 6.3, "carbohydrates_100g": 57.5, "fiber_100g": 0}}


def test_product_rating_uses_traffic_lights_and_processing():
    from healthbuddy import off
    f = off.to_food("3017620422003", SPREAD)
    r = f["product"]["rating"]
    assert r["verdict"] == "treat" and r["levels"]["sugars"] == "high" and r["levels"]["salt"] == "low"
    assert "ultra_processed" in r["reasons"]
    assert f["tags"]["allergens"] == ["milk", "soy", "tree_nut"] and f["tags"]["kind"] == "veg"
    assert f["product"]["traces"] == ["peanut"] and f["product"]["palm_oil"]
    assert f["product"]["additives"][0] == {"code": "E322", "name": "Lecithins (emulsifier)"}
    oats = off.rate({"fat": 6.5, "saturated-fat": 1.1, "sugars": 1, "salt": 0.01, "fibre": 10, "protein": 13}, "food", 1)
    assert oats["verdict"] == "good" and "high_fibre" in oats["reasons"]
    assert off.rate({}, "food", None)["verdict"] == "unknown"
    drink = off.rate({"fat": 0, "saturated-fat": 0, "sugars": 10.6, "salt": 0}, "drink", 4)
    assert drink["levels"]["sugars"] == "medium"  # drinks have lower thresholds than food


def test_product_endpoint_says_who_it_suits(client, monkeypatch):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid, allergies=["peanut"])
    kid = client.post("/members", json={"name": "Anu", "relation": "child", "allergies": ["milk"]}).json()["id"]
    from healthbuddy import off
    monkeypatch.setattr(off, "lookup", lambda conn, code, client=None: off.to_food(code, SPREAD))
    out = client.get("/products/3017620422003").json()
    fam = {m["id"]: m for m in out["family"]}
    assert fam[kid]["conflicts"] == ["milk"]
    assert fam[mid]["conflicts"] == [] and fam[mid]["may_contain"] == ["peanut"]
    assert out["product"]["rating"]["verdict"] == "treat"
    assert client.get("/products/12ab").status_code == 422


# ---------- grocery basket ----------

def test_basket_fits_budget_and_leaves_out_allergens(client):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid, allergies=["peanut"], diet="vegetarian")
    out = client.post("/basket/plan", json={"member_ids": [mid], "extra_people": 2, "days": 7, "budget": 2500}).json()
    assert out["within_budget"] and out["total"] <= 2500 and out["people"] == 3
    ids = {i["id"] for i in out["items"]}
    assert "peanuts_500g" not in ids and "groundnut_oil_1l" not in ids
    assert next(x for x in out["left_out"] if x["id"] == "peanuts_500g")["reason"] == "allergy"
    chicken = next((i for i in out["items"] if i["id"] == "chicken_1kg"), None)
    assert chicken is None or chicken["not_for"] == ["Asha"]  # extra people may eat chicken; Asha is vegetarian
    assert {i["group"] for i in out["items"]} >= {"cereal", "protein", "veg", "oil"}


def test_basket_tight_budget_shrinks_extras_first(client):
    signup(client)
    mid = me(client)["id"]
    roomy = client.post("/basket/plan", json={"member_ids": [mid], "days": 30, "budget": 20000}).json()
    tight = client.post("/basket/plan", json={"member_ids": [mid], "days": 30, "budget": 1500}).json()
    assert roomy["within_budget"] and not roomy["shrunk"]
    assert tight["total"] < roomy["total"] and "nuts" in tight["shrunk"]
    assert client.post("/basket/plan", json={"days": 7, "budget": 1000}).status_code == 422


def test_prices_without_ai_still_give_store_links(client):
    signup(client)
    out = client.post("/prices", json={"item": "Toor dal", "pack": "1 kg"}).json()
    assert out["live"] is None and out["notice"] == "ai_unavailable"
    assert out["stores"][0]["url"].startswith("https://www.bigbasket.com/ps/?q=Toor+dal+1+kg")
    assert out["nearby"].startswith("https://www.google.com/maps/search/")
    assert client.post("/prices", json={"item": "dal", "pincode": "012345"}).status_code == 422


def test_live_offers_keep_only_stores_the_search_found(client, monkeypatch):
    signup(client)
    from healthbuddy import gemini, prices
    monkeypatch.setattr(gemini, "enabled", lambda: True)
    found = prices.Offers(offers=[prices.Offer(store="BigBasket", price_inr=158, pack="1 kg", url="https://www.bigbasket.com/pd/1"),
                                  prices.Offer(store="Made up", price_inr=20, pack="1 kg", url="https://fake-store.example/x")])
    calls = []

    def fake_search(prompt, schema):
        calls.append(prompt)
        return found, [{"title": "bigbasket.com", "url": "https://vertexaisearch.cloud.google.com/r/1"}], "<div>chips</div>", "m"
    monkeypatch.setattr(gemini, "search", fake_search)
    out = client.post("/prices", json={"item": "Toor dal", "pack": "1 kg"}).json()
    assert [o["store"] for o in out["live"]["offers"]] == ["BigBasket"]
    assert out["live"]["search_html"] == "<div>chips</div>"
    again = client.post("/prices", json={"item": "Toor dal", "pack": "1 kg"}).json()
    assert again["live"]["cached"] and len(calls) == 1  # one web search per item, pack and place per day


# ---------- health conditions, water and treats ----------

def test_conditions_shape_suggestions_and_kidney_drops_protein_and_water_targets(client):
    signup(client)
    mid = me(client)["id"]
    m = adult(client, mid, conditions=["diabetes", "high_bp"])
    assert m["conditions"] == ["diabetes", "high_bp"] and m["water_target"] == 7
    out = client.get(f"/members/{mid}/suggest?on={TODAY}&hour=13").json()
    from healthbuddy import conditions
    assert not {i["id"] for i in out["items"]} & conditions.avoid_ids(["diabetes", "high_bp"])
    k = adult(client, mid, conditions=["kidney"])
    assert k["targets"]["protein_g"] is None and "kidney_doctor" in k["targets"]["notes"] and k["water_target"] is None
    assert client.get(f"/members/{mid}/suggest?on={TODAY}&hour=13").json()["focus"] != "protein"
    assert client.put(f"/members/{mid}", json={"name": "A", "relation": "self", "conditions": ["flu"]}).status_code == 422


def test_product_warns_members_with_matching_conditions(client, monkeypatch):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid, conditions=["diabetes", "high_bp"])
    from healthbuddy import off
    monkeypatch.setattr(off, "lookup", lambda conn, code, client=None: off.to_food(code, SPREAD))
    fam = client.get("/products/3017620422003").json()["family"][0]
    assert fam["warnings"] == ["diabetes:sugars"]  # salt is low, so no blood-pressure warning


def test_water_is_stored_per_day(client):
    signup(client)
    mid = me(client)["id"]
    assert client.put(f"/members/{mid}/water", json={"on": TODAY.isoformat(), "glasses": 3}).status_code == 200
    client.put(f"/members/{mid}/water", json={"on": TODAY.isoformat(), "glasses": 5})
    assert client.get(f"/members/{mid}/day?on={TODAY}").json()["water"] == 5
    assert client.put(f"/members/{mid}/water", json={"on": TODAY.isoformat(), "glasses": 99}).status_code == 422


def test_treats_offer_lighter_swaps_that_fit_and_respect_allergies(client):
    signup(client)
    mid = me(client)["id"]
    adult(client, mid, allergies=["peanut"], conditions=["diabetes"])
    out = client.get(f"/members/{mid}/treats?craving=sweet&on={TODAY}").json()
    ids = [s["id"] for s in out["swaps"]]
    assert ids and "peanut_chikki" not in ids and "rasgulla" not in ids  # peanut allergy; rasgulla avoided with diabetes
    assert all(s["kcal"] <= out["swaps"][-1]["kcal"] for s in out["swaps"])  # lightest first
    assert out["sugar_note"] is True
    savoury = client.get(f"/members/{mid}/treats?craving=savoury").json()
    assert all(s["saves"] >= 0 for s in savoury["swaps"])


def test_week_strip_totals_per_day(client):
    signup(client)
    mid = me(client)["id"]
    for d, n in ((TODAY, 2), (TODAY - timedelta(days=2), 1), (TODAY - timedelta(days=9), 4)):
        client.post("/meals", json={"member_id": mid, "eaten_on": d.isoformat(), "slot": "lunch", "source": "search",
                                    "items": [{"food_id": "idli", "quantity": n}]})
    days = client.get(f"/members/{mid}/week?end={TODAY}").json()["days"]
    assert len(days) == 7 and days[-1]["date"] == TODAY.isoformat()
    assert days[-1]["kcal"] == 69 and days[-3]["kcal"] == 34 and sum(d["kcal"] for d in days) == 103  # 9 days ago is outside


def test_food_item_by_id(client):
    signup(client)
    assert client.get("/foods/item/idli").json()["name"] == "Idli"
    assert client.get("/foods/item/nope").status_code == 404
