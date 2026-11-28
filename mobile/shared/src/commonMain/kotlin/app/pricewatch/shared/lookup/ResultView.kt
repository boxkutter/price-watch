package app.pricewatch.shared.lookup

import app.pricewatch.shared.format.toAmount

/** How a list of results is put in order. */
enum class SortBy(val label: String) {
    Match("Best match"),
    PriceLow("Price: low to high"),
    PriceHigh("Price: high to low"),
    Name("Name A–Z"),
    Brand("Brand A–Z"),
    SizeSmall("Size: small to large"),
    SizeLarge("Size: large to small"),
}

/** What is kept of a list of results. A filter with nothing chosen keeps everything; several filters all have to agree. */
data class ResultFilter(val brands: Set<String> = emptySet(), val sizes: Set<String> = emptySet()) {
    val active: Boolean get() = brands.isNotEmpty() || sizes.isNotEmpty()
}

/** One choice in a filter: what it is called, how many results have it. [key] is what the filter stores. */
data class Facet(val key: String, val label: String, val count: Int)

val ProductGroup.brandKey: String? get() = brand?.trim()?.lowercase()?.ifEmpty { null }
val ProductGroup.sizeKey: String? get() = size?.trim()?.lowercase()?.ifEmpty { null }

/** The brands found, A to Z, written with capitals when any store wrote it so. A brand two stores spell with different capitals counts once. */
fun brandFacets(groups: List<ProductGroup>): List<Facet> =
    groups.mapNotNull { g -> g.brandKey?.let { it to g.brand!!.trim() } }
        .groupBy({ it.first }, { it.second })
        .map { (key, labels) -> Facet(key, labels.firstOrNull { it != it.lowercase() } ?: labels.first(), labels.size) }
        .sortedBy { it.label.lowercase() }

/** The sizes found, smallest first (grams with grams, millilitres with millilitres, pieces with pieces). */
fun sizeFacets(groups: List<ProductGroup>): List<Facet> =
    groups.mapNotNull { g -> g.sizeKey?.let { it to g.size!!.trim() } }
        .groupBy({ it.first }, { it.second })
        .map { (key, labels) -> Facet(key, labels.firstOrNull { it != it.lowercase() } ?: labels.first(), labels.size) }
        .sortedWith(compareBy({ sizeAmount(it.key)?.first ?: 9 }, { sizeAmount(it.key)?.second ?: 0.0 }))

/** A size such as "1.5 kg", "330 ml", "0.33 l" or "6 st" as (kind, amount in g, ml or pieces); null when it is not one of these. */
fun sizeAmount(text: String?): Pair<Int, Double>? {
    val match = Regex("""^\s*(\d+(?:[.,]\d+)?)\s*(kg|g|l|dl|cl|ml|st|pcs)\s*$""", RegexOption.IGNORE_CASE).find(text ?: "") ?: return null
    val value = match.groupValues[1].replace(',', '.').toDoubleOrNull() ?: return null
    return when (match.groupValues[2].lowercase()) {
        "g" -> 0 to value
        "kg" -> 0 to value * 1000
        "ml" -> 1 to value
        "cl" -> 1 to value * 10
        "dl" -> 1 to value * 100
        "l" -> 1 to value * 1000
        else -> 2 to value
    }
}

fun filterGroups(groups: List<ProductGroup>, filter: ResultFilter): List<ProductGroup> =
    if (!filter.active) groups
    else groups.filter { g ->
        (filter.brands.isEmpty() || g.brandKey in filter.brands) && (filter.sizes.isEmpty() || g.sizeKey in filter.sizes)
    }

/** The results in the order asked. Whatever has no price, brand or size comes last, and equal ones keep the order they came in. */
fun sortGroups(groups: List<ProductGroup>, by: SortBy): List<ProductGroup> {
    fun price(g: ProductGroup) = g.cheapest.effectivePrice.toAmount()
    val lastNull = nullsLast<Double>()
    return when (by) {
        SortBy.Match -> groups.sortedWith(compareByDescending<ProductGroup> { it.storeCount }.thenComparing(compareBy(lastNull) { price(it) }))
        SortBy.PriceLow -> groups.sortedWith(compareBy(lastNull) { price(it) })
        SortBy.PriceHigh -> groups.sortedWith(compareBy(nullsLast<Double>(reverseOrder())) { price(it) })
        SortBy.Name -> groups.sortedBy { it.title.lowercase() }
        SortBy.Brand -> groups.sortedWith(compareBy<ProductGroup, String?>(nullsLast()) { it.brandKey }.thenBy { it.title.lowercase() })
        SortBy.SizeSmall -> groups.sortedWith(compareBy<ProductGroup, Double?>(nullsLast()) { g -> sizeAmount(g.size)?.let { it.first * 1e9 + it.second } }.thenBy { it.title.lowercase() })
        SortBy.SizeLarge -> groups.sortedWith(compareBy<ProductGroup, Double?>(nullsLast(reverseOrder())) { g -> sizeAmount(g.size)?.let { it.first * 1e9 + it.second } }.thenBy { it.title.lowercase() })
    }
}
