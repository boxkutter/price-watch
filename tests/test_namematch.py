"""Telling whether a store's item is the barcode's product, from names alone."""
from decimal import Decimal

import pytest

from app.connectors.base import PriceData
from app.namematch import Wanted, judge, pick
from app.naming import describe

GTIN = "07310130321085"


def item(name, brand="AXA", size=(Decimal(1500), "g"), price="19.95", gtin=None):
    return PriceData(sku=name, name=name, current_price=Decimal(price), regular_price=None,
                     currency="SEK", channel="online", source_url="https://x", gtin=gtin,
                     brand=brand, package_value=size[0] if size else None,
                     package_unit=size[1] if size else None)


def wanted(name="Havregryn Extra Fylliga 1,5KG AXA", brand="AXA"):
    parts = describe(name, brand)
    return Wanted(GTIN, name, parts.brand_key, parts.size, parts.pack, (parts.core,), ("havregryn axa",))


@pytest.mark.parametrize("candidate", [
    item("Havregryn Extra Fylliga 1500g AXA"),
    item("AXA Havregryn Extra Fylliga", size=(Decimal("1.5"), "kg")),
])
def test_the_same_product_worded_differently_is_recognised(candidate):
    assert judge(wanted(), candidate) >= 0.6


@pytest.mark.parametrize("candidate,why", [
    (item("Havregryn Extra Fylliga 750g AXA", size=(Decimal(750), "g")), "another size"),
    (item("Havregryn Extra Fylliga 1500g Garant", brand="Garant"), "another brand"),
    (item("Havregryn Fullkorn 1500g AXA"), "another product of the brand"),
    (item("Havregryn Extra Fylliga 2-pack 1500g AXA"), "a multipack"),
    (item("Havregryn Extra Fylliga AXA", size=None), "size not given: cannot be sure"),
    (item("Havregryn Extra Fylliga 1,5 kg", brand=None), "no AXA anywhere"),
    (item("Havregryn Extra Fylliga 1500g AXA", gtin="4006381333931"), "its own barcode says it is not"),
])
def test_what_is_not_shown_to_be_the_product_is_refused(candidate, why):
    assert judge(wanted(), candidate) is None, why


def test_a_candidates_own_barcode_settles_it():
    assert judge(wanted(), item("Something else entirely", gtin="7310130321085")) == 1.0


def test_of_several_matches_the_best_then_the_cheapest_is_taken():
    best = item("Havregryn Extra Fylliga 1500g AXA", price="21.00")
    looser = item("Havregryn Extra 1500g AXA", price="18.00")
    twin = item("Havregryn Extra Fylliga AXA 1500 g", price="19.00")
    found, _score = pick(wanted(), [looser, best, twin])
    assert found.current_price == Decimal("19.00")
    assert pick(wanted(), [item("Havregryn Fullkorn 1500g AXA")]) is None
