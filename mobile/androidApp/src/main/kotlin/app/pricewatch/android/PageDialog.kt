package app.pricewatch.android

import android.annotation.SuppressLint
import android.net.Uri
import android.webkit.CookieManager
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import androidx.activity.compose.BackHandler
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.compose.ui.window.Dialog
import androidx.compose.ui.window.DialogProperties
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.delay
import org.json.JSONTokener

/** A page to open for a shop's browser check, and where its HTML goes when the shop's real page has loaded. */
class PageRequest(val url: String, val ready: List<String>, val result: CompletableDeferred<String?>)

/** "ica.se" for handlaprivatkund.ica.se: pages of the same shop are fine to follow, other sites are not. */
internal fun siteOf(host: String?): String = host.orEmpty().split('.').takeLast(2).joinToString(".")

/**
 * The person's own browser view (the phone's WebView, which identifies itself as a browser like any other) for a shop's browser
 * check. It is hidden behind a "loading" card while the shop's page loads on its own. If the shop shows its check instead, the
 * card gives way to the page so the person can complete it, and the view hands the shop's real page over as soon as it has loaded.
 */
@SuppressLint("SetJavaScriptEnabled")
@Composable
fun PageDialog(request: PageRequest) {
    val site = remember(request.url) { siteOf(Uri.parse(request.url).host) }
    var showCheck by remember(request) { mutableStateOf(false) }
    var webView by remember(request) { mutableStateOf<WebView?>(null) }

    fun look(view: WebView) {
        view.evaluateJavascript("(function(){return document.documentElement.outerHTML})()") { json ->
            val html = runCatching { JSONTokener(json).nextValue() as? String }.getOrNull()
            if (html != null && request.ready.any { html.contains(it) }) request.result.complete(html)
        }
    }

    // The shop's page can replace itself after the check without a new load event: look now and then.
    LaunchedEffect(webView) {
        val view = webView ?: return@LaunchedEffect
        repeat(200) { delay(1_500); look(view) }
        request.result.complete(null)                           // five minutes: give up
    }
    // If the real page has not shown by itself soon, the shop wants a person: show them the page.
    LaunchedEffect(request) { delay(4_000); if (!request.result.isCompleted) showCheck = true }
    BackHandler { request.result.complete(null) }

    Dialog(onDismissRequest = { request.result.complete(null) },
        properties = DialogProperties(usePlatformDefaultWidth = false, dismissOnBackPress = false, dismissOnClickOutside = false)) {
        Surface(Modifier.fillMaxSize()) {
            Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
                Row(Modifier.fillMaxWidth().padding(start = 20.dp, end = 8.dp, top = 8.dp), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        if (showCheck) "$site wants to check you are a person" else "Loading from $site",
                        Modifier.weight(1f), style = MaterialTheme.typography.titleMedium,
                    )
                    TextButton(onClick = { request.result.complete(null) }) { Text("Cancel") }
                }
                if (showCheck) Text(
                    "Complete the check below. It carries on by itself afterwards.",
                    Modifier.padding(horizontal = 20.dp, vertical = 4.dp), style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Box(Modifier.fillMaxSize()) {
                    AndroidView(
                        factory = { context ->
                            WebView(context).apply {
                                settings.javaScriptEnabled = true
                                settings.domStorageEnabled = true
                                CookieManager.getInstance().setAcceptCookie(true)
                                webViewClient = object : WebViewClient() {
                                    // Stay on the shop's own site: the page is the shop's, and so is the check.
                                    override fun shouldOverrideUrlLoading(view: WebView, r: WebResourceRequest): Boolean =
                                        r.isForMainFrame && !(r.url.scheme == "https" && siteOf(r.url.host) == site)

                                    override fun onPageFinished(view: WebView, url: String?) { look(view) }
                                }
                                loadUrl(request.url)
                                webView = this
                            }
                        },
                        modifier = Modifier.fillMaxSize(),
                        onRelease = { it.stopLoading(); it.destroy() },
                    )
                    if (!showCheck) Surface(Modifier.fillMaxSize()) {
                        Column(Modifier.fillMaxSize().padding(32.dp), Arrangement.Center, Alignment.CenterHorizontally) {
                            CircularProgressIndicator()
                            Text("Opening the shop's page…", Modifier.padding(top = 16.dp), textAlign = TextAlign.Center,
                                style = MaterialTheme.typography.bodyMedium)
                        }
                    }
                }
            }
        }
    }
}
