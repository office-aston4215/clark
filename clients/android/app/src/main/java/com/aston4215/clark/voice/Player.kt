package com.aston4215.clark.voice

import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioTrack
import android.util.Log
import com.aston4215.clark.FRAME_MS
import java.util.concurrent.TimeUnit
import java.util.concurrent.locks.ReentrantLock
import kotlin.concurrent.withLock

/** A sentence's playback: `chars` heard so far (0 for one with no timings), `done` once it was played to its end. */
data class Position(val seq: Int, val chars: Int, val done: Boolean)

/**
 * Characters heard once `played` samples of a sentence at `rate` have played: the most of any timing whose time has
 * played, never less than `heard`. `timings`: (ms from the sentence's start, characters heard once that ms played),
 * from ElevenLabs' character end times or Azure's word boundaries (as `_chars` in
 * clients/windows/src/clark/device/voice.py).
 */
fun heardChars(timings: List<Pair<Int, Int>>, played: Long, rate: Int, heard: Int = 0): Int {
    val ms = played * 1000 / rate
    return maxOf(heard, timings.filter { it.first <= ms }.maxOfOrNull { it.second } ?: 0)
}

/**
 * What of each sentence the track has played, from its head position (frames since the track opened). A sentence is
 * done when all of its audio played and either it is complete (word-timed TTS: its stream ended; local: the next
 * sentence was announced) or it is local and the player ran dry (Supertonic frames carry no end mark). Not thread-safe:
 * `Player` calls it under its lock.
 */
internal class Positions {
    private class Sentence(val rate: Int, val local: Boolean) {
        val timings = mutableListOf<Pair<Int, Int>>()
        var queued = 0L // samples handed in
        var played = 0L
        var complete = false
        var chars = 0
    }

    private class Span(val seq: Int, val start: Long, val end: Long, var credited: Long = 0)

    private val sentences = sortedMapOf<Int, Sentence>()
    private val spans = ArrayDeque<Span>()
    private var written = 0L // frames written to the current track

    fun add(seq: Int, rate: Int, local: Boolean, samples: Int, timings: List<Pair<Int, Int>> = emptyList()) {
        val s = sentences.getOrPut(seq) { Sentence(rate, local) }
        s.queued += samples
        s.timings += timings
    }

    fun wrote(seq: Int, samples: Int) {
        spans.addLast(Span(seq, written, written + samples))
        written += samples
    }

    /** All its audio is here; the next `advance` reports it done once it all played (or there was none). */
    fun complete(seq: Int) {
        sentences[seq]?.complete = true
    }

    fun drained(head: Long) = head >= written

    /** The positions of the sentences that played since the last call, and those now done. */
    fun advance(head: Long, queueEmpty: Boolean): List<Position> {
        val touched = mutableSetOf<Int>()
        for (span in spans) {
            if (span.start >= head) break
            val now = minOf(head, span.end) - span.start
            if (now > span.credited) {
                sentences[span.seq]?.let {
                    it.played += now - span.credited
                    touched += span.seq
                }
                span.credited = now
            }
        }
        while (spans.firstOrNull()?.let { it.end <= head } == true) spans.removeFirst()
        val dry = queueEmpty && drained(head)
        val out = mutableListOf<Position>()
        for ((seq, s) in sentences.entries.toList()) {
            val done = s.played >= s.queued && (s.complete || s.local && dry)
            if (!done && seq !in touched) continue
            s.chars = heardChars(s.timings, s.played, s.rate, s.chars)
            out += Position(seq, s.chars, done)
            if (done) sentences.remove(seq)
        }
        return out
    }

    /** A new track (a new rate): its head starts at 0. Only once the old one drained. */
    fun restart() {
        spans.clear()
        written = 0
    }

    fun clear() {
        sentences.clear()
        restart()
    }
}

/**
 * Plays queued sentence audio in order on an `AudioTrack` (voice-communication usage, so the microphone's echo
 * canceller has it as its reference) and reports `onPosition` from the track's playback head, on the player's thread:
 * every sentence that advanced, in characters for word-timed TTS (`timings`) and as a whole sentence for local frames.
 * The track opens with the first audio and at a new sample rate (after the old one drained); `clear` drops what is
 * queued and silences at once; `stop` also ends the thread. Every `onPosition` comes from the player's thread, in order
 * (a sentence's `done` is its last report). Writes never block (`WRITE_NON_BLOCKING`), so everything runs under one
 * lock and `clear` never races a write.
 */
class Player(
    private val onPosition: (Position) -> Unit,
    private val onLevel: (Float) -> Unit = {},
    private val onDry: () -> Unit = {},
) {
    private class Piece(val seq: Int, val rate: Int, val pcm: ByteArray, var offset: Int = 0)

    private val lock = ReentrantLock()
    private val wake = lock.newCondition()
    private val queue = ArrayDeque<Piece>()
    private val positions = Positions()
    private var track: AudioTrack? = null
    private var rate = 0
    private var worker: Thread? = null
    private var changed = false // set by add, complete and stop; the thread clears it before each tick

    /** s16le mono `pcm` of sentence `seq`; `timings` as for `heardChars`, from that sentence's start. */
    fun add(seq: Int, rate: Int, pcm: ByteArray, timings: List<Pair<Int, Int>> = emptyList(), local: Boolean = false) {
        require(pcm.size % 2 == 0) { "16-bit audio has an even byte count" }
        lock.withLock {
            positions.add(seq, rate, local, pcm.size / 2, timings)
            if (pcm.isNotEmpty()) queue.addLast(Piece(seq, rate, pcm))
            if (worker == null) worker = Thread(::run, "clark-player").also { it.start() }
            poke()
        }
    }

    /** All of sentence `seq`'s audio is queued; the player's thread reports it done, after its other positions. */
    fun complete(seq: Int) = lock.withLock {
        positions.complete(seq)
        poke()
    }

    fun clear() = lock.withLock {
        queue.clear()
        positions.clear()
        close()
    }

    fun stop() = lock.withLock {
        clear()
        worker = null
        poke()
    }

    /** Under the lock: something changed, the thread looks again even if it was about to wait. */
    private fun poke() {
        changed = true
        wake.signalAll()
    }

    private fun run() {
        while (true) {
            val (out, idle) =
                lock.withLock {
                    if (worker !== Thread.currentThread()) return
                    changed = false
                    tick()
                }
            out.forEach(onPosition)
            if (idle) onDry()
            lock.withLock {
                // Nothing left to play: wait for add, complete or stop, not for the next frame.
                if (!changed) if (idle) wake.await() else wake.await(FRAME_MS.toLong(), TimeUnit.MILLISECONDS)
            }
        }
    }

    /**
     * Under the lock: positions first (a rate switch waits for them), then as much audio as the track takes now.
     * Returns the positions and whether all is played (no track counts as head 0, so a complete empty sentence is
     * reported too). The head is read once: idling and a rate switch rest on the same reading `advance` reported, so
     * audio that finishes in between is reported at the next tick, never skipped.
     */
    private fun tick(): Pair<List<Position>, Boolean> {
        val head = track?.let(::head) ?: 0
        val out = positions.advance(head, queue.isEmpty())
        val wrote = write(head)
        return out to (!wrote && queue.isEmpty() && positions.drained(head))
    }

    /** Returns whether anything was written (or a new track opened). */
    private fun write(head: Long): Boolean {
        val next = queue.firstOrNull() ?: return false
        val current = track
        if (current == null || next.rate != rate) {
            if (current != null && !positions.drained(head)) return false
            close()
            open(next.rate)
        }
        val track = track ?: return true
        while (true) {
            val piece = queue.firstOrNull() ?: break
            if (piece.rate != rate) break
            val n = track.write(piece.pcm, piece.offset, piece.pcm.size - piece.offset, AudioTrack.WRITE_NON_BLOCKING)
            if (n < 0) {
                Log.w(TAG, "playback write failed: $n")
                break
            }
            if (n > 0) {
                positions.wrote(piece.seq, n / 2)
                // ponytail: the level of what is written, heard one track buffer (about 80 ms) later; delay it when the
                // bars look early
                onLevel(level(piece.pcm, piece.offset, n))
            }
            piece.offset += n
            if (piece.offset < piece.pcm.size) break // the track is full
            queue.removeFirst()
        }
        return true // the queue had audio for this track: not idle, whatever the head said
    }

    private fun open(rate: Int) {
        this.rate = rate
        val format =
            AudioFormat.Builder()
                .setSampleRate(rate)
                .setChannelMask(AudioFormat.CHANNEL_OUT_MONO)
                .setEncoding(AudioFormat.ENCODING_PCM_16BIT)
                .build()
        val size =
            maxOf(
                AudioTrack.getMinBufferSize(rate, AudioFormat.CHANNEL_OUT_MONO, AudioFormat.ENCODING_PCM_16BIT),
                rate * 2 * FRAME_MS * 4 / 1000,
            )
        track =
            AudioTrack.Builder()
                .setAudioAttributes(
                    AudioAttributes.Builder()
                        .setUsage(AudioAttributes.USAGE_VOICE_COMMUNICATION)
                        .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH)
                        .build()
                )
                .setAudioFormat(format)
                .setBufferSizeInBytes(size)
                .setTransferMode(AudioTrack.MODE_STREAM)
                .build()
                .also {
                    // The default start threshold is the whole buffer: a sentence shorter than that would never start.
                    it.startThresholdInFrames = 1
                    it.play()
                }
        positions.restart()
    }

    private fun close() {
        track?.release() // a stream track stops at once on release; what it held is dropped
        track = null
    }

    private fun head(track: AudioTrack) = track.playbackHeadPosition.toLong() and 0xFFFFFFFFL

    private companion object {
        const val TAG = "clark.voice"
    }
}
