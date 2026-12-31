package com.aston4215.clark.voice

import android.os.SystemClock
import android.util.Log

/**
 * The phone's side of the voice latency bench (bench/voice_bench.py, docs/research/voice-latency.md).
 *
 * Nothing happens unless `on`, which only the debug build's BenchReceiver sets. Then `mark` logs `<name>
 * <elapsedRealtime ms> [detail]` under tag ClarkBench (every mark on the phone's one clock), and the microphone's sound
 * is replaced: silence, and the queued utterance. An utterance queued with `afterShownMs` starts that long after the
 * next assist gesture, whether the microphone is open by then or not: what was said before the first frame is lost, as
 * it would be from a person. The utterance files are trimmed, so `say_end` is the speech end.
 */
object Bench {
    private const val TAG = "ClarkBench"
    private const val BYTES_PER_MS = RATE * 2 / 1000
    private const val NEXT_FRAME = 0L
    private const val AFTER_SHOWN = -1L

    @Volatile var on = false
    @Volatile private var utterance: ByteArray? = null
    @Volatile private var afterShown = 0L
    @Volatile private var at = NEXT_FRAME // elapsedRealtime it starts at; AFTER_SHOWN: waits for the next gesture
    private var offset = -1 // bytes said so far; -1: not started (the microphone's thread only)
    private var micOpen = false

    fun mark(name: String, detail: String = "") {
        if (!on) return
        val now = SystemClock.elapsedRealtime()
        if (name == "shown" && at == AFTER_SHOWN) at = now + afterShown
        Log.i(TAG, "$name $now $detail".trimEnd())
    }

    /** The next utterance: 16 kHz mono s16le; `afterShownMs` null starts it at the next frame. */
    fun say(pcm: ByteArray, afterShownMs: Long?) {
        utterance = null
        offset = -1
        afterShown = afterShownMs ?: 0
        at = if (afterShownMs == null) NEXT_FRAME else AFTER_SHOWN
        utterance = pcm
    }

    /** Mic.start: the next frame is the conversation's first. */
    fun micStarted() {
        micOpen = false
    }

    /** What the conversation hears instead of `pcm` (the microphone's thread). */
    fun sound(pcm: ByteArray): ByteArray {
        if (!micOpen) {
            micOpen = true
            mark("mic_open")
        }
        if (!on) return pcm
        val out = ByteArray(pcm.size)
        val u = utterance ?: return out
        if (offset < 0) {
            val start = at
            val now = SystemClock.elapsedRealtime()
            if (start == AFTER_SHOWN || (start != NEXT_FRAME && now < start)) return out
            // the frame just read ends now: what was said before its start is gone
            val said = if (start == NEXT_FRAME) 0L else (now - start) * BYTES_PER_MS - pcm.size
            offset = said.coerceIn(0, u.size.toLong()).toInt() and 1.inv()
            mark("say_start", "skipped_ms=${offset / BYTES_PER_MS}")
        }
        val n = minOf(pcm.size, u.size - offset)
        u.copyInto(out, 0, offset, offset + n)
        offset += n
        if (offset >= u.size) {
            utterance = null
            mark("say_end")
        }
        return out
    }
}
