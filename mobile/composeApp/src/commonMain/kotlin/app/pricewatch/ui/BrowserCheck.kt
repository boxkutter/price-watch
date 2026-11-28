package app.pricewatch.ui

import app.pricewatch.shared.api.Challenge
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlin.time.Clock

/**
 * A shop's browser check ("are you a person?"). The service never gets past it. It hands the page to the person's
 * own browser view here, the person completes the check, and the page they get goes back to the service.
 * One page at a time, and the shop's minimum gap between pages is kept, as for any visitor.
 */
class BrowserCheck(private val platform: PlatformServices) {
    companion object {
        /** How many times in one lookup a shop may send the person to another page (each search it is asked is one page). */
        const val MAX_ROUNDS = 3
    }

    private val turn = Mutex()
    private val lastLoad = mutableMapOf<String, Long>()

    /**
     * Opens each page in a browser view and returns the pages that loaded, by address. Stops at the first page the person
     * gave up on (a page they cancelled is simply missing from the result).
     */
    suspend fun pages(tasks: List<Challenge>): Map<String, String> = turn.withLock {
        val got = linkedMapOf<String, String>()
        for (task in tasks.distinctBy { it.url }) {
            val host = task.url.substringAfter("://").substringBefore("/")
            val waitMs = (lastLoad[host] ?: 0L) + task.minIntervalSeconds * 1_000L - Clock.System.now().toEpochMilliseconds()
            if (waitMs > 0) delay(waitMs)
            val html = platform.loadPage(task.url, task.ready)
            lastLoad[host] = Clock.System.now().toEpochMilliseconds()
            if (html == null) break
            got[task.url] = html
        }
        got
    }
}
