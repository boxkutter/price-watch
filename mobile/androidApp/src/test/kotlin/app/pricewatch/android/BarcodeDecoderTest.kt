package app.pricewatch.android

import com.google.zxing.BarcodeFormat
import com.google.zxing.MultiFormatWriter
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class BarcodeDecoderTest {
    /** A real EAN-13 image: black bars on white, with a quiet margin, as a brightness array. */
    private fun render(code: String, format: BarcodeFormat = BarcodeFormat.EAN_13, scale: Int = 3): Triple<ByteArray, Int, Int> {
        val matrix = MultiFormatWriter().encode(code, format, 190, 60)
        val w = matrix.width * scale + 60
        val h = matrix.height * scale + 60
        val luma = ByteArray(w * h) { 255.toByte() }
        for (y in 0 until matrix.height * scale) for (x in 0 until matrix.width * scale) {
            if (matrix[x / scale, y / scale]) luma[(y + 30) * w + x + 30] = 0
        }
        return Triple(luma, w, h)
    }

    @Test fun readsAnEan13() {
        val (luma, w, h) = render("7310130321085")
        assertEquals("7310130321085", BarcodeDecoder().decode(luma, w, h))
    }

    @Test fun readsAnEan8() {
        val (luma, w, h) = render("73513537", BarcodeFormat.EAN_8)
        assertEquals("73513537", BarcodeDecoder().decode(luma, w, h))
    }

    @Test fun readsABarcodeThatTheSensorDeliveredSideways() {
        val (luma, w, h) = render("7310130321085")
        // the sensor turned the picture a quarter turn; the camera reports 90 degrees so we turn it back
        val (sideways, sw, sh) = BarcodeDecoder.rotate(luma, w, h, 270)
        val (upright, uw, uh) = BarcodeDecoder.rotate(sideways, sw, sh, 90)
        assertEquals("7310130321085", BarcodeDecoder().decode(upright, uw, uh))
        assertEquals(w, uw); assertEquals(h, uh)
    }

    @Test fun anEmptyFrameIsNotABarcode() {
        assertNull(BarcodeDecoder().decode(ByteArray(200 * 100) { 128.toByte() }, 200, 100))
    }

    @Test fun readsOnlyWhatIsInsideTheGuide() {
        // two barcodes in one frame, one above the other; the guide covers only the lower one
        val (a, w, h) = render("7310130321085")
        val (b, _, _) = render("4006381333931")
        val luma = a + b
        val lower = Crop(0, h, w, h)
        assertEquals("4006381333931", BarcodeDecoder().decode(luma, w, h * 2, lower))
        assertEquals("7310130321085", BarcodeDecoder().decode(luma, w, h * 2, Crop(0, 0, w, h)))
    }

    @Test fun theGuideIsTurnedBackIntoFramePixels() {
        // a 1080x2000 screen showing a 1440x1920 frame (centre-cropped to the screen): scale = 2000/1920
        val crop = BarcodeDecoder.cropFor(1080, 2000, 1440, 1920, 0.78f, 400f, slack = 1f)
        assertEquals(384, crop.height)                        // 400 px of screen is 384 px of frame
        assertEquals(808, crop.width)                         // 0.78 of 1080 px on screen is 808 px of frame
        assertEquals((1920 - 384) / 2, crop.top)
        assertEquals((1440 - 808) / 2, crop.left)
        assertEquals(Crop(0, 0, 100, 50), BarcodeDecoder.cropFor(0, 0, 100, 50, 0.78f, 400f))   // no view yet: whole frame
    }

    @Test fun aCodeNeedsTwoReadsInARowAndAMisreadStartsOver() {
        val steady = Steadiness(needed = 2, windowMs = 1_500)
        assertEquals(false, steady.see("7310130321085", 0))
        assertEquals(false, steady.see("0123456789012", 100))     // a different read: starts again
        assertEquals(true, steady.see("0123456789012", 200))
        val slow = Steadiness(needed = 2, windowMs = 1_500)
        assertEquals(false, slow.see("7310130321085", 0))
        assertEquals(false, slow.see("7310130321085", 5_000))     // too long ago to count
        assertEquals(true, slow.see("7310130321085", 5_100))
    }
}
