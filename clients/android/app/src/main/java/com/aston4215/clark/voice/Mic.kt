package com.aston4215.clark.voice

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import android.media.audiofx.AcousticEchoCanceler
import android.util.Log
import com.aston4215.clark.FRAME_MS
import kotlin.concurrent.thread

/** The microphone's rate: 16 kHz s16le mono, as the cloud STT providers and local STT take it. */
const val RATE = 16_000

/**
 * The microphone for a conversation: `AudioRecord` on the voice-communication source (the platform's call processing)
 * with `AcousticEchoCanceler` on its session where the phone has one, read in FRAME_MS frames on its own thread.
 * `LinkService.startMic` runs it under the `microphone` foreground service type.
 */
class Mic {
    @Volatile private var record: AudioRecord? = null // the open one; its reader thread stops when it changes

    /**
     * `onFrame(pcm)` and `onLost()` run on the microphone's thread; `onLost` once, when a read fails (the microphone
     * was taken away), not after `stop`. Throws when the microphone cannot be opened (no permission, in use).
     */
    @SuppressLint(
        "MissingPermission"
    ) // LinkService.startMic runs only with RECORD_AUDIO granted; a refusal throws here
    @Synchronized
    fun start(onFrame: (ByteArray) -> Unit, onLost: () -> Unit) {
        stop()
        val frame = RATE * 2 * FRAME_MS / 1000
        val size =
            maxOf(
                AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT),
                frame * 4,
            )
        val record =
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_COMMUNICATION,
                RATE,
                AudioFormat.CHANNEL_IN_MONO,
                AudioFormat.ENCODING_PCM_16BIT,
                size,
            )
        if (record.state != AudioRecord.STATE_INITIALIZED) {
            record.release()
            throw IllegalStateException("the microphone could not be opened")
        }
        val echo =
            try {
                val aec =
                    if (AcousticEchoCanceler.isAvailable()) {
                        AcousticEchoCanceler.create(record.audioSessionId)?.apply { enabled = true }
                    } else null
                try {
                    record.startRecording()
                    // Another app holding the microphone shows here: the recorder stays stopped.
                    check(record.recordingState == AudioRecord.RECORDSTATE_RECORDING) { "the microphone did not start" }
                } catch (e: Exception) {
                    aec?.release()
                    throw e
                }
                aec
            } catch (e: Exception) {
                record.release()
                throw e
            }
        Log.i(TAG, "microphone open, echo canceller ${if (echo?.enabled == true) "on" else "not available"}")
        this.record = record
        Bench.micStarted()
        thread(name = "clark-mic") {
            try {
                while (this.record === record) {
                    val pcm = ByteArray(frame)
                    var got = 0
                    while (got < frame && this.record === record) {
                        val n = record.read(pcm, got, frame - got)
                        if (n < 0) {
                            Log.w(TAG, "the microphone read failed: $n")
                            if (lost(record)) onLost()
                            return@thread
                        }
                        got += n
                    }
                    if (got == frame && this.record === record) onFrame(Bench.sound(pcm))
                }
            } finally { // the reader releases, so no read runs on a released recorder
                echo?.release()
                record.release()
            }
        }
    }

    /**
     * A blocked read returns at once and the reader stops. The recorder is stopped while it is still the open one, so
     * the reader cannot release it first; a read that fails meanwhile waits in `lost`, then sees the change.
     */
    @Synchronized
    fun stop() {
        val record = record ?: return
        try {
            record.stop()
        } finally { // a failing stop still lets the reader exit and release
            this.record = null
        }
    }

    /** True when `record` was still the open one (so the loss is news), and closes it. */
    @Synchronized
    private fun lost(record: AudioRecord): Boolean {
        if (this.record !== record) return false
        stop()
        return true
    }

    private companion object {
        const val TAG = "clark.voice"
    }
}
