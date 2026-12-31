package com.aston4215.clark.notify

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import kotlin.math.PI
import kotlin.math.sin

/**
 * A critical's alarm, as the Clark Prototype's (`AlarmTone`): 853 + 960 Hz (the US Emergency Alert System attention
 * tones) looped on the alarm stream, so silent and vibrate ringer modes do not mute it, as they mute a channel's sound.
 * One static track loops one second; both frequencies are whole cycles per second, so the loop is seamless. It sounds
 * from the critical's drawing until it is read (or gone), not only while the alarm screen is up.
 */
object AlarmTone {
    const val RATE = 44_100

    private var track: AudioTrack? = null

    fun buffer(): ShortArray =
        ShortArray(RATE) { n ->
            (0.9 * Short.MAX_VALUE * (0.5 * sin(2 * PI * 853 * n / RATE) + 0.5 * sin(2 * PI * 960 * n / RATE)))
                .toInt()
                .toShort()
        }

    /** A tone already sounding goes on. */
    @Synchronized
    fun start() {
        if (track != null) return
        val data = buffer()
        track =
            try {
                AudioTrack.Builder()
                    .setAudioAttributes(
                        AudioAttributes.Builder()
                            .setUsage(AudioAttributes.USAGE_ALARM)
                            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION)
                            .build()
                    )
                    .setAudioFormat(
                        AudioFormat.Builder()
                            .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                            .setSampleRate(RATE)
                            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                            .build()
                    )
                    .setBufferSizeInBytes(data.size * 2)
                    .setTransferMode(AudioTrack.MODE_STATIC)
                    .build()
                    .also { t ->
                        try {
                            t.write(data, 0, data.size)
                            t.setLoopPoints(0, RATE, -1)
                            t.play()
                        } catch (e: Exception) {
                            t.release()
                            throw e
                        }
                    }
            } catch (e: Exception) { // no audio output now: the next drawing tries again
                Log.w("clark.notify", "the alarm tone did not start: ${e::class.simpleName}")
                null
            }
    }

    @Synchronized
    fun stop() {
        track?.run {
            runCatching { stop() }
            release()
        }
        track = null
    }
}
