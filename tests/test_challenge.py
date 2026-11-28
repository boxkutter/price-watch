"""A retailer's browser check ("are you a person?") goes to the person's own browser, never past it.

ICA's manifest sets `on_challenge: ask_person`: the service keeps making its own requests, but when
the firewall serves the check it hands the page to the app, the person completes it, and the page they
get back is read. Uses ICA's real saved search page and its real saved check page.
"""
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from sqlalchemy import select

from app.connectors import registry
from app.connectors.base import ScanRequest
from app.connectors.contract import client_for
from app.connectors.manifest import load_manifest
from app.connectors.registry import BUILTIN_DIR
from app.db import SessionLocal
from app.models import Event, Job, Store
from app.worker import run_job, schedule_due
from tests.connector_modules import module_of
from tests.test_politeness import job_of

FIXTURES = Path(__file__).parent / "fixtures"
STATE_SEARCH = (FIXTURES / "ica_search_state.html").read_text(encoding="utf-8")
CHALLENGE = (FIXTURES / "ica_challenge.html").read_text(encoding="utf-8")
STORE = "1003395"
SEARCH_URL = f"https://handlaprivatkund.ica.se/stores/{STORE}/search?q=mj%C3%B6lk"
manifest = load_manifest(Path(BUILTIN_DIR) / "se.ica" / "manifest.yaml")
IcaConnector = module_of("se.ica").IcaConnector


class FakeIca:
    """ICA's shop that serves the browser check (HTTP 202) until told it is quiet."""

    def __init__(self):
        self.calls: list[httpx.Request] = []
        self.checking = True

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        if self.checking:
            return httpx.Response(202, text=CHALLENGE)
        return httpx.Response(200, text=STATE_SEARCH)


def make(site, **overrides):
    return IcaConnector({**manifest.model_dump(), **overrides}, client_for(manifest, httpx.MockTransport(site)))


# ---- the connector --------------------------------------------------------------------------------

def test_a_browser_check_is_handed_over_and_never_passed():
    site = FakeIca()
    snap = make(site).scan(STORE, "online", ScanRequest(query="mjölk"))
    assert snap.effective_status == "challenge" and len(site.calls) == 1        # asked once, not retried
    assert snap.challenge["url"] == SEARCH_URL and "window.__INITIAL_STATE__" in snap.challenge["ready"]
    assert snap.challenge["min_interval_seconds"] == 10 and snap.prices == []


def test_a_connector_not_set_to_ask_a_person_still_pauses():
    snap = make(FakeIca(), on_challenge="pause").scan(STORE, "online", ScanRequest(query="mjölk"))
    assert snap.effective_status == "access_blocked" and snap.challenge is None


def test_the_page_a_person_got_is_read_and_asks_the_shop_for_nothing():
    site = FakeIca()
    snap = make(site).scan(STORE, "online", ScanRequest(query="mjölk"), pages={SEARCH_URL: STATE_SEARCH})
    assert snap.effective_status == "success" and snap.prices and site.calls == [] and snap.requests == 0


def test_a_page_that_is_still_the_check_asks_the_person_again():
    site = FakeIca()
    snap = make(site).scan(STORE, "online", ScanRequest(query="mjölk"), pages={SEARCH_URL: CHALLENGE})
    assert snap.effective_status == "challenge" and site.calls == []


def test_a_page_for_another_store_is_never_read_even_when_a_person_supplies_it():
    other = STATE_SEARCH.replace('"retailerRegionId": "1003395"', '"retailerRegionId": "1004163"')
    snap = make(FakeIca()).scan(STORE, "online", ScanRequest(query="mjölk"), pages={SEARCH_URL: other})
    assert snap.effective_status == "extraction_failed" and snap.prices == []


# ---- through the service --------------------------------------------------------------------------

@pytest.fixture
def ica(cg, monkeypatch):
    site = FakeIca()
    monkeypatch.setitem(registry.CONNECTORS, "se.ica", make(site))
    assert cg.client.post("/v1/admin/connectors/se.ica/enable").status_code in (200, 204)
    with SessionLocal.begin() as db:
        row = Store(retailer_id="se.ica", external_id=STORE, name="ICA Maxi")
        db.add(row)
        db.flush()
        store_id = row.id
    assert cg.client.put(f"/v1/me/stores/{store_id}").status_code == 204
    return SimpleNamespace(client=cg.client, site=site, store_id=store_id, cg=cg)


def search(ica, **body):
    return ica.client.post("/v1/search/jobs", json={"query": "mjölk", "store_ids": [ica.store_id], **body})


def test_a_search_that_meets_the_check_says_which_page_to_open(ica):
    result = job_of(ica, search(ica))["result"]
    (entry,) = result["coverage"]
    assert entry["status"] == "challenge" and entry["challenge"]["url"] == SEARCH_URL
    assert result["complete"] is False and result["items"] == []


def test_asking_again_with_the_page_the_person_got_gives_the_results(ica):
    job_of(ica, search(ica))
    calls = len(ica.site.calls)
    again = job_of(ica, search(ica, pages={SEARCH_URL: STATE_SEARCH}))["result"]
    assert again["items"] and again["coverage"][0]["status"] == "complete"
    assert len(ica.site.calls) == calls                      # nothing was asked of ICA for it
    assert any("mjölk" in i["name"].lower() for i in again["items"])


def test_pages_only_from_the_retailers_own_addresses_are_accepted(ica):
    for url in ("https://evil.example.org/search", "http://handlaprivatkund.ica.se/stores/1/search"):
        assert search(ica, pages={url: "<html></html>"}).status_code == 422
    assert search(ica, pages={SEARCH_URL: "x" * 3_000_001}).status_code == 422
    many = {f"https://handlaprivatkund.ica.se/stores/{STORE}/search?q={n}": "<html></html>" for n in range(6)}
    assert search(ica, pages=many).status_code == 422


def test_the_pages_a_person_supplied_are_not_kept_in_the_job(ica):
    queued = search(ica, pages={SEARCH_URL: STATE_SEARCH})
    job_of(ica, queued)
    with SessionLocal() as db:
        assert "pages" not in db.get(Job, queued.json()["job_id"]).payload


def test_a_comparison_that_meets_the_check_says_so_in_its_row(ica):
    ica.cg.client.put(f"/v1/me/stores/{ica.cg.store_id}")
    from tests.test_barcodes import AXA
    result = job_of(ica, ica.client.post("/v1/compare/barcode", json={
        "gtin": AXA, "store_ids": [ica.store_id, ica.cg.store_id]}))["result"]
    row = next(r for r in result["rows"] if r["retailer_id"] == "se.ica")
    assert row["status"] == "challenge" and row["challenge"]["url"].startswith("https://handlaprivatkund.ica.se/")
    assert result["complete"] is False


# ---- a scheduled check, with nobody holding the phone ---------------------------------------------------

def watch_ica(ica):
    """A monitor on an ICA product, learned from a page the person supplied."""
    found = job_of(ica, search(ica, pages={SEARCH_URL: STATE_SEARCH}))["result"]["items"][0]
    body = {"name": found["name"], "type": "exact_product", "store_id": ica.store_id, "interval_minutes": 60,
            "conditions": {"listing_id": found["listing_id"]}}
    mid = ica.client.post("/v1/monitors", json=body).json()["id"]
    return mid


def test_a_scheduled_check_that_meets_the_check_waits_and_tells_the_person(ica):
    mid = watch_ica(ica)
    assert job_of(ica, ica.client.post(f"/v1/monitors/{mid}/check"))["state"] == "challenge"
    with SessionLocal() as db:
        event = db.scalar(select(Event).where(Event.type == "verification.needed"))
        assert event.monitor_id == mid and event.payload["retailer_id"] == "se.ica"
    waiting = ica.client.get("/v1/verifications").json()["items"]
    assert [w["monitor_id"] for w in waiting] == [mid]
    assert waiting[0]["url"].startswith("https://handlaprivatkund.ica.se/stores/") and waiting[0]["ready"]
    # it is not asked again while it waits, however long it has been due
    with SessionLocal.begin() as db:
        from app.models import Monitor, utcnow
        db.get(Monitor, mid).next_due_at = utcnow()
    calls = len(ica.site.calls)
    assert schedule_due() == 0 and not run_job() and len(ica.site.calls) == calls


def test_giving_back_the_page_finishes_the_check_and_the_monitor_carries_on(ica):
    mid = watch_ica(ica)
    job_of(ica, ica.client.post(f"/v1/monitors/{mid}/check"))
    url = ica.client.get("/v1/verifications").json()["items"][0]["url"]
    ica.site.checking = False
    sent = ica.client.post(f"/v1/monitors/{mid}/page", json={"url": url, "html": STATE_SEARCH})
    # a search page is not the product's page: the check simply finds nothing there yet
    assert sent.status_code == 202
    done = job_of(ica, sent)
    assert done["state"] in ("succeeded", "partial", "not_found")
    assert ica.client.get("/v1/verifications").json()["items"] == []
    with SessionLocal.begin() as db:
        from app.models import Monitor, utcnow
        db.get(Monitor, mid).next_due_at = utcnow()
    assert schedule_due() == 1                              # its schedule resumes


def test_another_persons_monitor_and_a_foreign_page_are_refused(ica):
    mid = watch_ica(ica)
    assert ica.client.post(f"/v1/monitors/{mid}/page", json={
        "url": "https://evil.example.org/p", "html": "<html></html>"}).status_code == 422
    assert ica.client.post("/v1/monitors/no-such/page", json={
        "url": SEARCH_URL, "html": "<html></html>"}).status_code == 404
