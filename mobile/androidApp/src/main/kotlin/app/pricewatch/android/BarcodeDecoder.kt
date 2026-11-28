package app.pricewatch.android

import com.google.zxing.BarcodeFormat
import com.google.zxing.BinaryBitmap
import com.google.zxing.DecodeHintType
import com.google.zxing.MultiFormatReader
import com.google.zxing.NotFoundException
import com.google.zxing.PlanarYUVLuminanceSource
import com.google.zxing.common.HybridBinarizer

/** The part of a frame to read: only what is inside the on-screen guide, so a barcode beside it is ignored. */
data class Crop(val left: Int, val top: Int, val width: Int, val height: Int)

/** Reads product barcodes (EAN-13, EAN-8, UPC-A) from a camera frame's brightness values. UPC-E is not read: it is
 *  what a few stray bars on a label are most often mistaken for, and shops here do not use it. */
class BarcodeDecoder {
    private val reader = MultiFormatReader().apply {
        setHints(
            mapOf(
                DecodeHintType.POSSIBLE_FORMATS to listOf(BarcodeFormat.EAN_13, BarcodeFormat.EAN_8, BarcodeFormat.UPC_A),
                DecodeHintType.TRY_HARDER to true,
            ),
        )
    }

    /** [luma] holds [width] x [height] brightness values, row by row, upright (already turned by the camera's rotation).
     *  Only [crop] is read when given. */
    fun decode(luma: ByteArray, width: Int, height: Int, crop: Crop? = null): String? = try {
        val c = crop ?: Crop(0, 0, width, height)
        val source = PlanarYUVLuminanceSource(luma, width, height, c.left, c.top, c.width, c.height, false)
        reader.decodeWithState(BinaryBitmap(HybridBinarizer(source))).text
    } catch (_: NotFoundException) {
        null
    } catch (_: com.google.zxing.ReaderException) {
        null
    } finally {
        reader.reset()
    }

    companion object {
        /**
         * Where the on-screen guide lies in a frame. The preview fills the view and is cropped to it (centre crop),
         * so the guide's pixels on screen are turned back into frame pixels by the same scale. [slack] widens the
         * area a little so a barcode just inside the guide still reads.
         */
        fun cropFor(viewWidth: Int, viewHeight: Int, frameWidth: Int, frameHeight: Int, guideWidthFraction: Float, guideHeightPx: Float, slack: Float = 1.15f): Crop {
            if (viewWidth <= 0 || viewHeight <= 0) return Crop(0, 0, frameWidth, frameHeight)
            val scale = maxOf(viewWidth / frameWidth.toFloat(), viewHeight / frameHeight.toFloat())
            val w = minOf(frameWidth, (viewWidth * guideWidthFraction * slack / scale).toInt()).coerceAtLeast(1)
            val h = minOf(frameHeight, (guideHeightPx * slack / scale).toInt()).coerceAtLeast(1)
            return Crop((frameWidth - w) / 2, (frameHeight - h) / 2, w, h)
        }

        /** Turns a frame clockwise by [degrees] (0, 90, 180 or 270): camera sensors are not upright. */
        fun rotate(data: ByteArray, width: Int, height: Int, degrees: Int): Triple<ByteArray, Int, Int> = when (degrees) {
            90 -> {
                val out = ByteArray(data.size)
                for (y in 0 until height) for (x in 0 until width) out[x * height + (height - 1 - y)] = data[y * width + x]
                Triple(out, height, width)
            }
            180 -> Triple(data.reversedArray(), width, height)
            270 -> {
                val out = ByteArray(data.size)
                for (y in 0 until height) for (x in 0 until width) out[(width - 1 - x) * height + y] = data[y * width + x]
                Triple(out, height, width)
            }
            else -> Triple(data, width, height)
        }
    }
}

/**
 * A code is accepted only when the camera has read the same digits in [needed] frames within [windowMs]:
 * a single frame can misread a smudge or a neighbouring label, a steady read cannot.
 */
class Steadiness(private val needed: Int = 2, private val windowMs: Long = 1_500) {
    private var code: String? = null
    private var count = 0
    private var last = 0L

    fun see(read: String, nowMs: Long): Boolean {
        if (read != code || nowMs - last > windowMs) { code = read; count = 0 }
        count++
        last = nowMs
        return count >= needed
    }
}
