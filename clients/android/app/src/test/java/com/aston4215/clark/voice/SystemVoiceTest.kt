package com.aston4215.clark.voice

import java.nio.ByteBuffer
import java.nio.ByteOrder
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

private fun wav(
    rate: Int,
    samples: Int,
    channels: Int = 1,
    bits: Int = 16,
    extra: ByteArray = ByteArray(0),
): ByteArray {
    val data = samples * channels * bits / 8
    val b = ByteBuffer.allocate(44 + extra.size + data).order(ByteOrder.LITTLE_ENDIAN)
    b.put("RIFF".toByteArray()).putInt(36 + extra.size + data).put("WAVE".toByteArray())
    b.put("fmt ".toByteArray())
        .putInt(16)
        .putShort(1)
        .putShort(channels.toShort())
        .putInt(rate)
        .putInt(rate * channels * bits / 8)
        .putShort((channels * bits / 8).toShort())
        .putShort(bits.toShort())
    b.put(extra) // an unknown chunk before the data
    b.put("data".toByteArray()).putInt(data)
    return b.array()
}

class SystemVoiceTest {
    @Test
    fun rangesBecomeTimings() {
        // (start, end, frame) at 22.05 kHz: the characters before `start` have played when its frame is reached
        val timings = rangeTimings(listOf(Triple(0, 5, 0), Triple(5, 9, 11_025)), 22_050)
        assertEquals(listOf(0 to 0, 500 to 5), timings)
    }

    @Test
    fun wavHeaderParsed() {
        val parsed = parseWav(wav(22_050, 2_205, extra = "LIST".toByteArray() + byteArrayOf(2, 0, 0, 0, 1, 2)))
        assertEquals(22_050, parsed.rate)
        assertEquals(2_205 * 2, parsed.pcm.size)
        assertEquals("resampled to the player's 16 kHz", 1_600 * 2, resampled(parsed).size)
        assertThrows(ProviderError::class.java) { parseWav(wav(22_050, 10, channels = 2)) }
        assertThrows(ProviderError::class.java) { parseWav(ByteArray(10)) }
    }

    @Test
    fun wavBoundsRefused() {
        assertThrows(ProviderError::class.java) { parseWav(wav(7_999, 10)) }
        assertThrows(ProviderError::class.java) { parseWav(wav(48_001, 10)) }
        parseWav(wav(8_000, 10))
        parseWav(wav(48_000, 10))
        // a data chunk that claims more than the file holds
        val lying =
            wav(22_050, 10).also {
                it[40] = 0x7F
                it[41] = 0x7F
            } // data size field at 40..43
        assertThrows(ProviderError::class.java) { parseWav(lying) }
    }

    @Test
    fun onlyAnInstalledKoreanVoiceIsChosen() {
        val voices =
            listOf(
                VoiceInfo("en-us-x-a", "en-US", true),
                VoiceInfo("ko-kr-x-b", "ko-KR", false),
                VoiceInfo("ko-kr-x-c", "ko-KR", true),
            )
        assertEquals("ko-kr-x-c", pickVoice(voices, null))
        assertEquals("en-us-x-a", pickVoice(voices, "en-us-x-a"))
        assertThrows(ProviderError::class.java) { pickVoice(voices, "missing") }
        // no Korean voice installed: never the platform's default
        assertThrows(ProviderError::class.java) { pickVoice(voices.take(2), null) }
    }
}

class SystemRecognizerTest {
    @Test
    fun neverClarksOwnRecognizer() {
        val services =
            listOf(
                "com.aston4215.clark" to "ClarkRecognitionService",
                "com.google.android.tts" to "Rec",
                "x.y" to "Other",
            )
        assertEquals("com.google.android.tts" to "Rec", pickRecognizer(services, "com.aston4215.clark"))
        // only Clark's own is left: none (the chain falls back)
        assertEquals(null, pickRecognizer(services.take(1), "com.aston4215.clark"))
        assertEquals(null, pickRecognizer(emptyList(), "com.aston4215.clark"))
    }

    @Test
    fun koreanSupportIsRead() {
        assertEquals(true, speaksKorean(listOf("en-US", "ko-KR")))
        assertEquals(true, speaksKorean(listOf("ko_KR")))
        assertEquals(false, speaksKorean(listOf("en-US", "kok-IN")))
        assertEquals(false, speaksKorean(null))
    }
}
