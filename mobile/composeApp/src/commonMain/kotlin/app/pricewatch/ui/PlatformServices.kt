package app.pricewatch.ui

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import app.pricewatch.shared.session.AppUpdate
import app.pricewatch.shared.session.NotificationPrefs

/** Where an app update has got to. */
sealed interface InstallState {
    data object Idle : InstallState
    data class Downloading(val percent: Int?) : InstallState
    data class Failed(val message: String) : InstallState
}

/** What only the phone can do. Android implements this in `androidApp`; the iPhone version will too. */
interface PlatformServices {
    val appVersionName: String
    val appVersionCode: Int

    /** What this device is called in the server's list of signed-in apps, like "Android (Pixel 9a)". */
    val deviceName: String

    /** Whether the system lets the app show notifications right now. */
    fun notificationsAllowed(): Boolean
    fun requestNotificationPermission(onResult: (Boolean) -> Unit)
    fun openNotificationSettings()

    /** Starts (or stops) looking for new events in the background, as often as the preferences say. */
    fun applyNotificationSchedule(prefs: NotificationPrefs, signedIn: Boolean)

    /** Looks for new events right now and reports how many notices were found, or null if it failed. */
    suspend fun checkForEventsNow(): Int?

    fun openUrl(url: String)

    /**
     * Opens [url] in a browser view of the phone's own, for a shop's browser check: the person completes it when it shows
     * one. Returns the page's HTML once it contains any of [ready] (it is the shop's page, not the check), or null when
     * the person gives up. Needs [PageHost] to be on screen.
     */
    suspend fun loadPage(url: String, ready: List<String>): String?

    /** Draws the browser view while [loadPage] is waiting. Part of the app's root. */
    @Composable
    fun PageHost()

    /** Downloads the update (checking its checksum) and hands it to the system installer. */
    fun installUpdate(update: AppUpdate, onState: (InstallState) -> Unit)

    /** A camera view that reads barcodes and calls [onCode] with each new code it sees. */
    @Composable
    /** The camera, reading barcodes inside the on-screen guide ([guideWidthFraction] of the width, [guideHeight] tall, centred). */
    fun BarcodeScanner(modifier: Modifier, guideWidthFraction: Float, guideHeight: androidx.compose.ui.unit.Dp, onCode: (String) -> Unit)
}
