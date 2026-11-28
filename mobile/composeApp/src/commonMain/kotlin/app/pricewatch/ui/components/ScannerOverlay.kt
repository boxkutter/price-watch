package app.pricewatch.ui.components

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.statusBars
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Close
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import app.pricewatch.shared.format.asBarcode
import app.pricewatch.ui.AppModel
import app.pricewatch.ui.ScanPurpose

/** The full-screen camera, for comparing prices or for giving a product its barcode. */
@Composable
fun ScannerOverlay(model: AppModel, purpose: ScanPurpose) {
    BackHandler { model.stopScan() }
    var typing by remember { mutableStateOf(false) }
    Box(Modifier.fillMaxSize().background(Color.Black)) {
        model.platform.BarcodeScanner(Modifier.fillMaxSize(), GuideWidthFraction, GuideHeight, model::scanned)
        ScanGuide(Modifier.align(Alignment.Center))
        TextButton(
            onClick = { typing = true },
            modifier = Modifier.align(Alignment.BottomCenter).windowInsetsPadding(WindowInsets.navigationBars).padding(bottom = 8.dp),
        ) { Text("Type the number instead", color = Color.White) }
        Text(
            when (purpose) {
                ScanPurpose.Lookup, ScanPurpose.Compare -> "Point the camera at a barcode"
                is ScanPurpose.LinkBarcode -> "Scan the barcode of\n${purpose.productName}"
            },
            color = Color.White, style = MaterialTheme.typography.titleMedium, textAlign = TextAlign.Center,
            modifier = Modifier.align(Alignment.BottomCenter).windowInsetsPadding(WindowInsets.navigationBars).padding(start = 32.dp, end = 32.dp, bottom = 64.dp),
        )
        IconButton(
            onClick = model::stopScan,
            modifier = Modifier.align(Alignment.TopStart).windowInsetsPadding(WindowInsets.statusBars).padding(16.dp)
                .background(Color.Black.copy(alpha = 0.4f), CircleShape),
        ) { Icon(Icons.Default.Close, "Close", tint = Color.White) }
    }
    if (typing) TypeBarcodeDialog(onDismiss = { typing = false }, onDone = { typing = false; model.scanned(it) })
}

/** The guide's size: the camera reads only inside it, so it is shared with the scanner. */
const val GuideWidthFraction = 0.78f
val GuideHeight = 170.dp

/** A frame to hold the barcode in, and a red line sweeping up and down inside it: the barcode is read only here. */
@Composable
private fun ScanGuide(modifier: Modifier) {
    val sweep = rememberInfiniteTransition(label = "scan line")
    val position by sweep.animateFloat(
        0.06f, 0.94f,
        infiniteRepeatable(tween(1_400, easing = LinearEasing), RepeatMode.Reverse),
        label = "position",
    )
    val red = Color(0xFFFF3B30)
    Canvas(modifier.fillMaxWidth(GuideWidthFraction).height(GuideHeight)) {
        val corner = 28.dp.toPx()
        val width = 4.dp.toPx()
        val w = size.width
        val h = size.height
        fun bracket(x: Float, y: Float, dx: Float, dy: Float) {
            drawLine(Color.White, Offset(x, y), Offset(x, y + dy * corner), width, StrokeCap.Round)
            drawLine(Color.White, Offset(x, y), Offset(x + dx * corner, y), width, StrokeCap.Round)
        }
        bracket(0f, 0f, 1f, 1f); bracket(w, 0f, -1f, 1f); bracket(0f, h, 1f, -1f); bracket(w, h, -1f, -1f)
        val y = h * position
        drawRect(Brush.verticalGradient(listOf(Color.Transparent, red.copy(alpha = 0.35f), Color.Transparent), y - 18.dp.toPx(), y + 18.dp.toPx()), Offset(0f, y - 18.dp.toPx()), Size(w, 36.dp.toPx()))
        drawLine(red, Offset(8.dp.toPx(), y), Offset(w - 8.dp.toPx(), y), 2.dp.toPx(), StrokeCap.Round)
    }
}

@Composable
private fun TypeBarcodeDialog(onDismiss: () -> Unit, onDone: (String) -> Unit) {
    var digits by remember { mutableStateOf("") }
    val code = asBarcode(digits)
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text("Type the barcode") },
        text = {
            OutlinedTextField(
                digits, { digits = it.filter { c -> c.isDigit() }.take(14) }, singleLine = true, label = { Text("Number under the bars") },
                shape = MaterialTheme.shapes.medium, keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                supportingText = { Text("8, 12, 13 or 14 digits") },
            )
        },
        confirmButton = { Button(onClick = { code?.let(onDone) }, enabled = code != null) { Text("OK") } },
        dismissButton = { TextButton(onClick = onDismiss) { Text("Cancel") } },
    )
}
