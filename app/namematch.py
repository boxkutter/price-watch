"""Finding a scanned barcode's item by its name, in a store that cannot look up barcodes.

ICA, Willys and others match no barcode in their search. But once any source has told us what a
barcode is (a store that does know it, an earlier scan, the open reference database), the item can
be asked for by name there. A name is only a guess, so nothing is accepted on the name alone: the
brand, the package size and the pack count must all agree, and the other words must mostly agree
too. A candidate that carries a barcode of its own must carry this one. What cannot be settled that
way is reported as not found by name, never as a different product's price.
"""
import time
from collections import defaultdict, deque
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app import reference
from app.barcodes import product_for_gtin
from app.connectors import registry
from app.connectors.base import PriceData, ScanRequest, Snapshot
from app.gtin import normalize_gtin
from app.models import ReferenceProduct, Store
from app.names import product_names, similarity
from app.naming import Size, describe, display_name, size_in_text, tokens
from app.pricing import base_quantity
from app.retrieval import fetch, is_cached

# How alike the other words of two names must be (brand and size already agree). Looser when the
# brand is unknown, because then less has been checked.
MIN_SIMILARITY = 0.6
MIN_SIMILARITY_NO_BRAND = 0.75
MAX_QUERIES = 2


@dataclass(frozen=True)
class Wanted:
    gtin14: str
    label: str                                   # the name shown to a person
    brand_key: str | None
    size: Size | None
    pack: str | None
    cores: tuple[frozenset[str], ...]            # the name words of every name we know for it
    queries: tuple[str, ...]                     # what a store is asked, most specific first


# When this service last asked each retailer for an item by name (the worker is the only place it is
# done, so a plain per-process record is enough); a restart forgets it, which only means a short grace.
_asked: dict[str, deque[float]] = defaultdict(deque)


def can_search_by_name(retailer_id: str) -> bool:
    """Whether a store may be asked for a barcode's item by name: it can be searched, and its
    manifest has not ruled this out (a store with a strict firewall)."""
    info = registry.retailer(retailer_id) or {}
    return (info.get("capabilities", {}).get("product_search") == "supported"
            and info.get("barcode_name_search", True))


def why_not_by_name(retailer_id: str, known: bool) -> str:
    """Why a store that cannot look up a barcode is not asked for it by name (`known`: it is known what the barcode is)."""
    info = registry.retailer(retailer_id) or {}
    if info.get("capabilities", {}).get("product_search") != "supported":
        return "This store can be searched neither by barcode nor by name"
    if not info.get("barcode_name_search", True):
        return "Not asked by name: this chain is set not to be asked for items by name, to keep its firewall quiet"
    return ("This store cannot search by barcode, and what this barcode is is not known yet, "
            "so it cannot be searched by name")


def allowance(retailer_id: str, now: float | None = None) -> int:
    """How many more name searches this retailer may be sent this hour."""
    now = time.monotonic() if now is None else now
    recent = _asked[retailer_id]
    while recent and now - recent[0] > 3600:
        recent.popleft()
    cap = (registry.retailer(retailer_id) or {}).get("max_name_searches_per_hour", 12)
    return max(0, cap - len(recent))


def has_spare(retailer_id: str) -> bool:
    """Whether this retailer still has over half its hourly name searches: a second look for what a
    typed search missed only takes from a share that scans of a barcode have first call on."""
    cap = (registry.retailer(retailer_id) or {}).get("max_name_searches_per_hour", 12)
    return allowance(retailer_id) * 2 > cap


def wanted_for(db: Session, gtin14: str, learned: list[PriceData] | None = None) -> Wanted | None:
    """What the barcode is, from what is already known: items a store just returned for it
    (`learned`), the catalogue's names for it, and the reference database's cached answer. None when
    nothing says what it is, or nothing says how big it is (then a name could match the wrong size)."""
    seen: list[tuple[str, str | None, Size | None]] = []     # (name, brand, size) per source
    for item in learned or []:
        seen.append((item.name, item.brand, base_quantity(item.package_value, item.package_unit)))
    product = product_for_gtin(db, gtin14)
    if product:
        size = base_quantity(product.package_value, product.package_unit)
        seen += [(n.name, product.brand, size) for n in product_names(db, product)]
    ref = db.get(ReferenceProduct, gtin14)
    if ref is not None and ref.status == "found" and ref.name:
        found = size_in_text(ref.quantity_text)
        # the reference may list several brands ("Arla, Arla Foods"): the first is the one on the pack
        first = (ref.brand or "").split(",")[0].strip() or None
        seen.append((ref.name, first, found[0] if found else None))
    if not seen:
        return None
    first_name, first_brand = seen[0][0], next((b for _n, b, _s in seen if b), None)
    parts = [describe(name, brand or first_brand, None, None) for name, brand, _s in seen]
    size = next((s for _n, _b, s in seen if s), None) or next((p.size for p in parts if p.size), None)
    if size is None:
        return None
    brand_key = next((p.brand_key for p in parts if p.brand_key), None)
    pack = next((p.pack for p in parts if p.pack), None)
    cores = tuple(dict.fromkeys(p.core for p in parts if p.core))
    if not cores:
        return None
    plain = display_name(first_name, first_brand)
    words = plain.split()
    # the whole name with its brand first; then just the first words, in case the store is fussy
    queries = [" ".join(filter(None, [plain, first_brand])), " ".join(words[:2])]
    asked = tuple(q for q in dict.fromkeys(queries) if q)[:MAX_QUERIES]
    return Wanted(gtin14, first_name, brand_key, size, pack, cores, asked)


def wanted_or_identify(db: Session, gtin14: str, learned: list[PriceData] | None = None) -> Wanted | None:
    """`wanted_for`, and when nothing known says what the barcode is, ask the reference database once."""
    wanted = wanted_for(db, gtin14, learned)
    if wanted is None and reference.identify(db, gtin14):
        wanted = wanted_for(db, gtin14, learned)
    return wanted


def _carries(words: set[str], brand_key: str) -> bool:
    return all(any(b == w or (len(b) >= 4 and b in w) for w in words) for b in brand_key.split())


def judge(wanted: Wanted, item: PriceData) -> float | None:
    """How sure we are that `item` is the wanted product (1.0: its own barcode says so), or None
    when it is not, or cannot be shown to be."""
    if item.gtin:
        try:
            return 1.0 if normalize_gtin(item.gtin) == wanted.gtin14 else None
        except ValueError:
            pass
    parts = describe(item.name, item.brand, item.package_value, item.package_unit)
    if parts.size != wanted.size or parts.pack != wanted.pack:
        return None
    if wanted.brand_key and not _carries(set(tokens(item.brand)) | set(tokens(item.name)), wanted.brand_key):
        return None
    score = max((similarity(core, parts.core)[0] for core in wanted.cores), default=0.0)
    return score if score >= (MIN_SIMILARITY if wanted.brand_key else MIN_SIMILARITY_NO_BRAND) else None


def pick(wanted: Wanted, candidates: list[PriceData]) -> tuple[PriceData, float] | None:
    """The candidate that is the wanted product; of several, the best match, then the cheapest."""
    judged = [(score, item) for item in candidates if (score := judge(wanted, item)) is not None]
    if not judged:
        return None
    score, item = min(judged, key=lambda j: (-j[0], j[1].current_price))
    return item, round(score, 2)


@dataclass
class ByName:
    snapshot: Snapshot | None
    item: PriceData | None
    score: float | None
    skipped: dict | None
    requests: int


def search_by_name(db: Session, store: Store, connector, wanted: Wanted, channel: str = "online",
                   fresh: bool = False, pages: dict[str, str] | None = None) -> ByName:
    """Ask the store for the item by name (at most MAX_QUERIES requests) and keep only a candidate
    that is shown to be the wanted product."""
    snapshot, requests = None, 0
    for query in wanted.queries:
        request = ScanRequest(query=query)
        kept = not fresh and not pages and is_cached(store, connector, channel, request)    # a kept answer sends nothing
        if not kept and allowance(store.retailer_id) <= 0:
            return ByName(snapshot, None, None, {
                "status": "rate_limited",
                "detail": "Not searched by name: this chain has had its hourly share of name searches"},
                requests)
        snapshot, skipped = fetch(db, store, connector, channel, request, fresh=fresh, pages=pages)
        if skipped:
            return ByName(None, None, None, skipped, requests)
        if not kept and snapshot.requests:           # a page a person supplied sent nothing either
            _asked[store.retailer_id].append(time.monotonic())
            requests += snapshot.requests
        if snapshot.effective_status not in ("success", "not_found"):
            break
        found = pick(wanted, [p for p in snapshot.prices if p.channel == channel])
        if found:
            return ByName(snapshot, found[0], found[1], None, requests)
    return ByName(snapshot, None, None, None, requests)

