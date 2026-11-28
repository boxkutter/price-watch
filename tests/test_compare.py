"""Standing in a store with a barcode: compare the same item across your other stores."""
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app import namematch
from app.config import settings
from app.connectors import registry
from app.db import SessionLocal
from app.models import Job, Store
from app.worker import run_job
from tests.test_barcodes import AXA, ean13
from tests.test_coop import KEY, FakeCoop
from tests.test_coop import connector as coop_connector
from tests.test_politeness import job_of

AXA_AT_COOP = {"id": AXA, "ean": AXA, "name": "Havregryn", "manufacturerName": "AXA",
               "packageSize": 1500.0, "packageSizeInformation": "1500 g", "packageSizeUnit": "Gram",
               "salesPriceData": {"b2cPrice": 17.5, "b2bPrice": 16.5}, "availableOnline": True}


@pytest.fixture
def shops(cg, monkeypatch):
    """Two retailers that sell the same barcode: City Gross at 19.95, Coop at 17.50."""
    monkeypatch.setenv("COOP_API_KEY", KEY)
    coop = FakeCoop()
    coop.items.append(AXA_AT_COOP)
    monkeypatch.setitem(registry.CONNECTORS, "se.coop", coop_connector(coop))
    with SessionLocal.begin() as db:
        store = Store(retailer_id="se.coop", external_id="255700", name="Coop Häggvik")
        db.add(store)
        db.flush()
        coop_store = store.id
    return SimpleNamespace(client=cg.client, cg=cg, cg_site=cg.site, coop=coop,
                           cg_store=cg.store_id, coop_store=coop_store, store_id=cg.store_id)


def compare(sh, **body):
    return sh.client.post("/v1/compare/barcode", json={"gtin": AXA, **body})


def mine(sh, *store_ids):
    for store_id in store_ids:
        assert sh.client.put(f"/v1/me/stores/{store_id}").status_code == 204


def rows(result):
    return {r["retailer_id"]: r for r in result["rows"]}


# ---- my stores ---------------------------------------------------------------------------------

def test_you_choose_the_stores_you_compare_across(shops):
    assert shops.client.get("/v1/me/stores").json()["items"] == []
    mine(shops, shops.cg_store, shops.coop_store, shops.coop_store)        # idempotent
    items = shops.client.get("/v1/me/stores").json()["items"]
    assert sorted(i["retailer_id"] for i in items) == ["se.citygross", "se.coop"]
    assert shops.client.put("/v1/me/stores/no-such").status_code == 404
    assert shops.client.delete(f"/v1/me/stores/{shops.coop_store}").status_code == 204
    assert [i["retailer_id"] for i in shops.client.get("/v1/me/stores").json()["items"]] == ["se.citygross"]


def test_the_number_of_stores_per_person_is_capped(shops, monkeypatch):
    monkeypatch.setattr(settings, "max_my_stores", 1)
    mine(shops, shops.cg_store)
    assert shops.client.put(f"/v1/me/stores/{shops.coop_store}").status_code == 429


# ---- comparing -------------------------------------------------------------------------------

def test_scanning_in_one_store_finds_the_same_item_in_the_others_and_shows_the_saving(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    queued = compare(shops, here_store_id=shops.cg_store)
    assert queued.status_code == 202
    first = queued.json()
    assert [r["status"] for r in first["known"]] == ["unknown", "unknown"]  # nothing known yet
    assert first["known"][0]["store_id"] == shops.cg_store                 # the store you are in is first
    assert shops.cg_site.calls == [] and shops.coop.calls == []             # the API itself contacts nobody

    job = job_of(shops, queued)
    result = job["result"]
    assert job["state"] == "succeeded" and result["complete"] and result["requests"] == 2
    by = rows(result)
    assert by["se.citygross"]["current_price"] == "19.95" and by["se.coop"]["current_price"] == "17.50"
    assert by["se.coop"]["is_cheapest"] and not by["se.citygross"]["is_cheapest"]
    assert result["cheapest"]["store_name"] == "Coop Häggvik"
    assert result["saving_vs_here"] == {"amount": "-2.45", "percent": "-12.3"}   # cheaper than where you stand
    assert by["se.citygross"]["vs_cheapest"] == {"amount": "2.45", "percent": "14.0"}
    assert by["se.coop"]["unit_price"] == {"amount": "11.67", "unit": "kg"}
    assert len(shops.cg_site.calls) == 1 and len(shops.coop.calls) == 1        # exactly one request per store
    assert result["product"]["barcode"]["source"] == "retailer"
    assert result["product"]["retailers"] == ["se.citygross", "se.coop"] and result["product"]["listings"] == 2


def test_the_next_scan_answers_instantly_from_the_catalogue_and_refreshes_from_the_cache(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    job_of(shops, compare(shops, here_store_id=shops.cg_store))
    calls = len(shops.cg_site.calls) + len(shops.coop.calls)

    again = compare(shops, here_store_id=shops.cg_store).json()
    known = rows({"rows": again["known"]})
    assert known["se.coop"]["source"] == "catalogue" and known["se.coop"]["current_price"] == "17.50"
    assert known["se.coop"]["age_seconds"] < 60 and again["cheapest"]["store_name"] == "Coop Häggvik"
    assert again["status"] in ("queued", "running")
    refreshed = job_of(shops, SimpleNamespace(status_code=202, json=lambda: again))
    assert refreshed["state"] == "succeeded"
    assert len(shops.cg_site.calls) + len(shops.coop.calls) == calls  # the 10 minute cache: no new requests


def test_known_prices_can_be_asked_for_without_any_live_lookup(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    job_of(shops, compare(shops))
    jobs_before = _job_count()
    instant = compare(shops, refresh=False)
    assert instant.status_code == 200 and "job_id" not in instant.json()
    assert instant.json()["cheapest"]["store_name"] == "Coop Häggvik" and _job_count() == jobs_before


def _job_count() -> int:
    with SessionLocal() as db:
        return len(db.scalars(select(Job)).all())


def test_a_store_that_does_not_sell_it_is_a_clear_answer_not_a_failure(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    shops.coop.items.remove(AXA_AT_COOP)
    result = job_of(shops, compare(shops))["result"]
    by = rows(result)
    assert by["se.coop"]["status"] == "not_found" and "does not list" in by["se.coop"]["detail"]
    assert result["complete"] and result["status"] == "success"
    assert result["cheapest"]["store_name"] == "City Gross Borås"


def test_a_paused_store_is_reported_and_never_contacted(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    shops.client.post("/v1/admin/connectors/se.coop/pause")
    result = job_of(shops, compare(shops))["result"]
    assert rows(result)["se.coop"]["status"] == "paused" and shops.coop.calls == []
    assert result["status"] == "partial" and not result["complete"]
    assert result["cheapest"]["store_name"] == "City Gross Borås"  # the others still answer


def test_a_store_whose_connector_cannot_search_by_barcode_uses_linked_products(shops, monkeypatch):
    mine(shops, shops.cg_store, shops.coop_store)
    job_of(shops, compare(shops))                      # learn both listings (and so the mapping)
    capabilities = registry.retailer("se.coop")["capabilities"]
    monkeypatch.setitem(capabilities, "barcode_search", "unsupported")
    shops.coop.calls.clear()
    retrieval_clear()
    via_mapping = job_of(shops, compare(shops))["result"]
    assert rows(via_mapping)["se.coop"]["status"] == "found"
    body = shops.coop.calls[-1].content.decode()
    assert AXA in body and "entities/by-id" in str(shops.coop.calls[-1].url)  # asked by linked product id

    unknown = ean13("400638133393")                    # a product no store has been linked for
    nothing = job_of(shops, compare(shops, gtin=unknown))["result"]
    assert rows(nothing)["se.coop"]["status"] == "unknown_mapping"
    assert "not known yet" in rows(nothing)["se.coop"]["detail"] and nothing["status"] == "partial"


def retrieval_clear():
    from app import retrieval
    retrieval.clear_cache()


def test_a_disabled_connector_is_skipped(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    shops.client.post("/v1/admin/connectors/se.coop/disable")
    result = job_of(shops, compare(shops))["result"]
    assert rows(result)["se.coop"]["status"] == "disabled" and shops.coop.calls == []


@pytest.mark.parametrize("body,status,fragment", [
    ({"gtin": "4006381333932"}, 422, "check digit"),
    ({"gtin": ean13("209021910000")}, 422, "store-internal"),
    ({"gtin": AXA}, 422, "Choose the stores"),                        # no stores chosen yet
    ({"gtin": AXA, "store_ids": ["no-such-store"]}, 404, "Store not found"),
])
def test_bad_comparisons_are_refused_clearly(shops, body, status, fragment):
    response = shops.client.post("/v1/compare/barcode", json=body)
    assert response.status_code == status and fragment in response.json()["message"]
    assert shops.cg_site.calls == [] and shops.coop.calls == []


def test_the_number_of_stores_checked_live_is_capped(shops, monkeypatch):
    monkeypatch.setattr(settings, "max_compare_stores", 1)
    mine(shops, shops.cg_store, shops.coop_store)
    refused = compare(shops)
    assert refused.status_code == 422 and "At most 1 stores" in refused.json()["message"]
    assert compare(shops, store_ids=[shops.cg_store]).status_code == 202


def test_comparisons_share_the_per_user_lookup_budget_with_searches(shops, monkeypatch):
    mine(shops, shops.cg_store, shops.coop_store)
    monkeypatch.setattr(settings, "max_pending_searches_per_user", 1)
    assert compare(shops).status_code == 202
    busy = shops.client.post("/v1/search/jobs", json={"query": "havre", "store_ids": [shops.cg_store]})
    assert busy.status_code == 429 and busy.headers["Retry-After"] == "60"
    assert compare(shops).status_code == 429
    assert run_job()


def test_repeating_a_scan_with_an_idempotency_key_returns_the_same_job(shops):
    mine(shops, shops.cg_store, shops.coop_store)
    headers = {"Idempotency-Key": "scan-1"}
    body = {"gtin": AXA, "here_store_id": shops.cg_store}
    first = shops.client.post("/v1/compare/barcode", headers=headers, json=body)
    second = shops.client.post("/v1/compare/barcode", headers=headers, json=body)
    assert first.json()["job_id"] == second.json()["job_id"]
    assert shops.client.post("/v1/compare/barcode", headers=headers, json={**body, "refresh": False}
                             ).status_code == 409


def test_a_barcode_search_also_uses_linked_products_for_stores_without_barcode_search(shops, monkeypatch):
    mine(shops, shops.cg_store, shops.coop_store)
    job_of(shops, compare(shops))
    monkeypatch.setitem(registry.retailer("se.coop")["capabilities"], "barcode_search", "unsupported")
    retrieval_clear()
    shops.coop.calls.clear()
    found = job_of(shops, shops.client.post("/v1/search/jobs", json={
        "gtin": AXA, "store_ids": [shops.coop_store]}))["result"]
    assert found["items"] and found["items"][0]["name"].startswith("Havregryn")
    unmapped = job_of(shops, shops.client.post("/v1/search/jobs", json={
        "gtin": ean13("400638133393"), "store_ids": [shops.coop_store]}))["result"]
    assert unmapped["coverage"][0]["status"] == "unknown_mapping" and unmapped["items"] == []


# ---- stores that cannot look up a barcode are asked for the item by name -----------------------

@pytest.fixture
def by_name(shops, monkeypatch):
    """Coop cannot look up barcodes (and no Coop listing is linked yet), as with ICA or Willys."""
    monkeypatch.setitem(registry.retailer("se.coop")["capabilities"], "barcode_search", "unsupported")
    mine(shops, shops.cg_store, shops.coop_store)
    return shops


def test_a_store_that_cannot_look_up_barcodes_is_asked_for_the_item_by_name(by_name):
    result = job_of(by_name, compare(by_name, here_store_id=by_name.cg_store))["result"]
    coop = rows(result)["se.coop"]
    assert coop["status"] == "found" and coop["current_price"] == "17.50"
    assert coop["matched_by"] == "name" and coop["matched_name"] == "Havregryn AXA 1500 g" and coop["match_score"] == 1.0
    assert rows(result)["se.citygross"]["matched_by"] == "barcode"
    assert result["cheapest"]["store_name"] == "Coop Häggvik" and result["complete"]
    assert "Havregryn" in by_name.coop.calls[-1].content.decode()          # asked by name, not by barcode


def test_the_store_that_knows_the_barcode_is_asked_first_whatever_the_order(by_name):
    ordered = by_name.client.post("/v1/compare/barcode", json={
        "gtin": AXA, "store_ids": [by_name.coop_store, by_name.cg_store]}).json()
    assert [r["status"] for r in job_of(by_name, SimpleNamespace(status_code=202, json=lambda: ordered))[
        "result"]["rows"]] == ["found", "found"]                     # the rows keep the order asked


def test_an_item_with_another_barcode_is_not_taken_for_the_item(by_name):
    other = ean13("400638133393")
    by_name.coop.items[-1] = {**AXA_AT_COOP, "id": other, "ean": other}      # same name, another product
    coop = rows(job_of(by_name, compare(by_name))["result"])["se.coop"]
    assert coop["status"] == "not_found" and "same brand and size" in coop["detail"]


def test_nothing_is_searched_by_name_when_nothing_says_what_the_barcode_is(by_name):
    unknown = ean13("400638133393")
    result = job_of(by_name, compare(by_name, gtin=unknown))["result"]
    assert rows(result)["se.coop"]["status"] == "unknown_mapping"
    assert not any("havregryn" in c.content.decode().casefold() for c in by_name.coop.calls)


def test_a_store_without_any_search_is_said_to_be_unsearchable(by_name, monkeypatch):
    monkeypatch.setitem(registry.retailer("se.coop")["capabilities"], "product_search", "unsupported")
    row = rows(job_of(by_name, compare(by_name))["result"])["se.coop"]
    assert row["status"] == "unknown_mapping" and "neither by barcode nor by name" in row["detail"]


def test_a_barcode_lookup_in_search_also_finds_it_by_name_in_the_other_stores(by_name):
    job = job_of(by_name, by_name.client.post("/v1/search/jobs", json={
        "gtin": AXA, "store_ids": [by_name.cg_store, by_name.coop_store]}))
    result = job["result"]
    assert {i["store_id"] for i in result["items"]} == {by_name.cg_store, by_name.coop_store}
    coop = next(i for i in result["items"] if i["store_id"] == by_name.coop_store)
    assert coop["current_price"] == "17.50" and coop["via"] == "barcode name"
    assert coop["like_key"] == next(i for i in result["items"] if i["store_id"] == by_name.cg_store)["like_key"]
    assert all(c["status"] == "complete" for c in result["coverage"])


# ---- a barcode no store knows is identified by the reference database -------------------------

@pytest.fixture
def off_knows_it(shops, monkeypatch):
    """Open Food Facts knows a barcode no store lists, and no store can look barcodes up."""
    import httpx

    from app import reference
    code = ean13("731013032108")                                      # a barcode of its own
    site = {"code": code, "status": 1, "product": {
        "code": code, "product_name_sv": "Havregryn", "brands": "AXA, AXA Foods", "quantity": "1,5 kg"}}
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(200, json=site) if request.url.path.endswith(code.lstrip("0") + ".json") \
            else httpx.Response(404)
    monkeypatch.setattr(reference, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(reference, "_client", None)
    monkeypatch.setitem(registry.retailer("se.coop")["capabilities"], "barcode_search", "unsupported")
    monkeypatch.setitem(registry.retailer("se.citygross")["capabilities"], "barcode_search", "unsupported")
    mine(shops, shops.cg_store, shops.coop_store)
    shops.code, shops.seen = code, seen
    return shops


def test_a_barcode_no_store_can_identify_is_identified_by_the_reference_and_searched_by_name(off_knows_it):
    sh = off_knows_it
    sh.coop.items[-1] = {**AXA_AT_COOP, "id": sh.code, "ean": sh.code}
    result = job_of(sh, compare(sh, gtin=sh.code))["result"]
    coop = rows(result)["se.coop"]
    assert coop["status"] == "found" and coop["matched_by"] == "name" and coop["current_price"] == "17.50"
    assert len(sh.seen) == 1                                          # one request to the reference
    again = job_of(sh, compare(sh, gtin=sh.code))["result"]           # remembered: not asked again
    assert rows(again)["se.coop"]["status"] == "found" and len(sh.seen) == 1


def test_the_reference_is_asked_only_when_nothing_else_says_what_the_barcode_is(shops, monkeypatch):
    import httpx

    from app import reference
    asked: list[str] = []
    monkeypatch.setattr(reference, "_transport", httpx.MockTransport(
        lambda r: asked.append(r.url.path) or httpx.Response(404)))
    monkeypatch.setattr(reference, "_client", None)
    monkeypatch.setitem(registry.retailer("se.coop")["capabilities"], "barcode_search", "unsupported")
    mine(shops, shops.cg_store, shops.coop_store)
    job_of(shops, compare(shops))                       # City Gross knows the barcode itself
    assert asked == []
    nothing = job_of(shops, compare(shops, gtin=ean13("400638133393")))["result"]
    assert len(asked) == 3 and rows(nothing)       # one lookup: each of the three sister sites once
    assert rows(nothing)["se.coop"]["status"] == "unknown_mapping"
    job_of(shops, compare(shops, gtin=ean13("400638133393")))
    assert len(asked) == 3                               # a miss is remembered too


def test_the_reference_can_be_switched_off_and_a_slow_down_is_respected(off_knows_it, monkeypatch):
    from app import reference
    monkeypatch.setattr(settings, "reference_enabled", False)
    result = job_of(off_knows_it, compare(off_knows_it, gtin=off_knows_it.code))["result"]
    assert rows(result)["se.coop"]["status"] == "unknown_mapping" and off_knows_it.seen == []
    monkeypatch.setattr(settings, "reference_enabled", True)
    monkeypatch.setattr(reference, "_cooldown_until", 10**12)
    result = job_of(off_knows_it, compare(off_knows_it, gtin=off_knows_it.code))["result"]
    assert rows(result)["se.coop"]["status"] == "unknown_mapping" and off_knows_it.seen == []


# ---- keeping a strict firewall quiet ----------------------------------------------------------------

def test_a_chain_set_not_to_be_asked_by_name_is_never_contacted_for_it(by_name, monkeypatch):
    monkeypatch.setitem(registry.retailer("se.coop"), "barcode_name_search", False)    # as ICA ships
    result = job_of(by_name, compare(by_name))["result"]
    coop = rows(result)["se.coop"]
    assert coop["status"] == "unknown_mapping" and "set not to be asked" in coop["detail"]
    assert by_name.coop.calls == [] and result["cheapest"]["store_name"] == "City Gross Borås"


def test_name_searches_to_one_chain_are_capped_per_hour(by_name, monkeypatch):
    import time

    from app import namematch
    monkeypatch.setitem(registry.retailer("se.coop"), "max_name_searches_per_hour", 2)
    namematch._asked["se.coop"].extend([time.monotonic()] * 2)                         # its share is used
    assert namematch.allowance("se.coop") == 0
    coop = rows(job_of(by_name, compare(by_name))["result"])["se.coop"]
    assert coop["status"] == "rate_limited" and "hourly share" in coop["detail"] and by_name.coop.calls == []
    assert namematch.allowance("se.coop", now=time.monotonic() + 3601) == 2            # an hour later: free again


def test_only_requests_actually_sent_use_up_the_share(by_name):
    from app import namematch
    job_of(by_name, compare(by_name))             # two searches are sent to Coop (the fake shop misses the first)
    assert len(namematch._asked["se.coop"]) == 2 == len(by_name.coop.calls)
    job_of(by_name, compare(by_name))             # now linked to the barcode: asked by product id, not by name
    assert len(namematch._asked["se.coop"]) == 2 and "entities/by-id" in str(by_name.coop.calls[-1].url)


# ---- a typed search is repeated for what it found with a barcode, in the stores that missed it ----

def typed(sh, text, *stores):
    return job_of(sh, sh.client.post("/v1/search/jobs", json={"query": text, "store_ids": list(stores)}))["result"]


def only(result, store_id):
    return [i for i in result["items"] if i["store_id"] == store_id]


def test_what_the_typed_words_found_with_a_barcode_is_asked_for_in_the_store_that_missed_it(by_name):
    # "axa" is in City Gross's name for it, but Coop's search (by name) does not return it for those words
    result = typed(by_name, "axa", by_name.cg_store, by_name.coop_store)
    (coop,) = only(result, by_name.coop_store)
    (citygross,) = only(result, by_name.cg_store)
    assert coop["current_price"] == "17.50" and coop["via"] == "barcode name"
    assert coop["like_key"] == citygross["like_key"] == "barcode:07310130321085"   # grouped as one item
    assert all(c["status"] == "complete" for c in result["coverage"])


def test_nothing_more_is_asked_for_an_item_the_store_already_returned(by_name):
    result = typed(by_name, "havregryn", by_name.cg_store, by_name.coop_store)
    axa = [i for i in only(result, by_name.coop_store) if "AXA" in i["name"]]
    assert len(axa) == 1 and axa[0]["via"] is None
    # one search for the typed words, then two name searches for City Gross's other item (Gyllenhamars), not for AXA
    bodies = [c.content.decode().casefold() for c in by_name.coop.calls]
    assert len(bodies) == 3 and not any("havregryn axa" in b for b in bodies[1:])


def test_another_item_with_the_same_name_is_not_taken_for_it(by_name):
    other = ean13("400638133393")
    by_name.coop.items[-1] = {**AXA_AT_COOP, "id": other, "ean": other}
    assert only(typed(by_name, "axa", by_name.cg_store, by_name.coop_store), by_name.coop_store) == []


def test_a_store_that_cannot_be_searched_at_all_is_left_as_it_was(by_name, monkeypatch):
    monkeypatch.setitem(registry.retailer("se.coop")["capabilities"], "product_search", "unsupported")
    result = typed(by_name, "axa", by_name.cg_store, by_name.coop_store)
    assert [c["status"] for c in result["coverage"]] == ["complete", "unsupported"]
    assert by_name.coop.calls == []


def test_a_chain_low_on_name_searches_keeps_them_for_barcode_scans(by_name, monkeypatch):
    monkeypatch.setitem(registry.retailer("se.coop"), "max_name_searches_per_hour", 2)
    namematch._asked["se.coop"].extend([time.monotonic()] * 1)          # half the share is gone
    assert only(typed(by_name, "axa", by_name.cg_store, by_name.coop_store), by_name.coop_store) == []
