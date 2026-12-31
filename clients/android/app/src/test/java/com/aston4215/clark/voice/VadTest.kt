package com.aston4215.clark.voice

import com.aston4215.clark.FRAME_MS
import java.io.File
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Silero VAD (the model setup fetched) on the Windows tests' speech fixture, in the link's 20 ms frames. */
class VadTest {
    private fun file(property: String) =
        File(System.getProperty(property) ?: error("system property $property is not set"))

    private fun frames(pcm: ByteArray) = pcm.toList().chunked(RATE * 2 * FRAME_MS / 1000) { it.toByteArray() }

    @Test
    fun speechFixtureHasOnset() {
        Vad(file("clark.vadModel").readBytes()).use { vad ->
            for (frame in frames(ByteArray(RATE * 2))) assertFalse("silence is not speech", vad.speech(frame))
            assertTrue(
                "no onset in the speech fixture",
                frames(file("clark.speech").readBytes()).any { vad.speech(it) },
            )
            vad.reset()
            assertFalse("reset forgets the speech", vad.speech(ByteArray(0))) // no new window: the verdict kept
        }
    }
}
