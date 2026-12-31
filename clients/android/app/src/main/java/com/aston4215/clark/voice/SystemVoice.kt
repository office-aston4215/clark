package com.aston4215.clark.voice

import android.app.Activity
import android.content.BroadcastReceiver
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.media.AudioFormat
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.speech.RecognitionListener
import android.speech.RecognitionService
import android.speech.RecognitionSupport
import android.speech.RecognitionSupportCallback
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import android.util.Log
import com.aston4215.clark.EntryToken
import com.aston4215.clark.ProviderEntry
import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.ExecutionException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.TimeoutException
import java.util.concurrent.atomic.AtomicInteger
import kotlin.concurrent.thread

/*
 * The `system` voice provider: the phone's own SpeechRecognizer and TextToSpeech, no token and no account (the twin of
 * clients/windows/src/clark/device/system_voice.py). Checked against developer.android.com (Context7):
 * - SpeechRecognizer: every call on the main thread; `createOnDeviceSpeechRecognizer` throws unless
 *   `isOnDeviceRecognitionAvailable`; `checkRecognitionSupport` (API 33) lists `installedOnDeviceLanguages`;
 *   `RecognizerIntent.EXTRA_AUDIO_SOURCE` takes a ParcelFileDescriptor the caller closes, with the sampling rate,
 *   encoding and channel count extras, and the session ends when that audio is closed or the recognizer ends it.
 *   EXTRA_SEGMENTED_SESSION is not used: "depending on the recognizer implementation, this value may have no effect",
 *   so a final result starts the next round on a new pipe, which works with every recognizer.
 * - TextToSpeech: `synthesizeToFile` is asynchronous, results come through an UtteranceProgressListener; `onRangeStart`
 *   (start, end, frame) is called only when the engine supplies timing, so a voice without it gives a sentence with
 *   no timings (its characters count as heard when it ends); `frame` counts frames at the WAV's sample rate.
 * As on Windows: with no `entry.voice` the first installed Korean voice is used, never the platform default, and a
 * missing Korean recognizer or voice fails with a message so the provider chain falls back.
 */

private const val LANGUAGE = "ko-KR"
private const val TAG = "ClarkSystemVoice"

/** How long `start` waits for the platform to be ready (the recognizer's language check, TextToSpeech's init). */
const val SYSTEM_READY_SECONDS = 10L

internal const val NO_KOREAN_RECOGNIZER =
    "Install the Korean speech recognition language: Settings > System > Languages > Speech recognition."
internal const val NO_KOREAN_VOICE = "Install a Korean voice: Settings > System > Languages > Text-to-speech output."

private fun mainHandler() = Handler(Looper.getMainLooper())

/** Waits until `what` is ready; throws its failure, or after SYSTEM_READY_SECONDS lets go of it (`release`). */
private fun CompletableFuture<Unit>.await(what: String, release: () -> Unit) {
    try {
        get(SYSTEM_READY_SECONDS, TimeUnit.SECONDS)
    } catch (e: ExecutionException) {
        throw e.cause ?: e
    } catch (e: TimeoutException) {
        release()
        throw ProviderError("$what did not answer")
    }
}

// --- pure parts

/** A WAV's samples (16-bit mono) and their rate. */
class Wav(val rate: Int, val pcm: ByteArray)

private fun unreadable(): Nothing = throw ProviderError("the voice wrote audio that cannot be read")

/** The format and data chunks of a RIFF/WAVE file; anything but 16-bit mono PCM is refused. */
fun parseWav(bytes: ByteArray): Wav {
    if (
        bytes.size < 12 ||
            String(bytes, 0, 4, Charsets.US_ASCII) != "RIFF" ||
            String(bytes, 8, 4, Charsets.US_ASCII) != "WAVE"
    )
        unreadable()
    val b = ByteBuffer.wrap(bytes).order(ByteOrder.LITTLE_ENDIAN)
    var rate = 0
    var at = 12
    while (at + 8 <= bytes.size) {
        val id = String(bytes, at, 4, Charsets.US_ASCII)
        val size = b.getInt(at + 4).toLong() and 0xFFFFFFFFL
        val body = at + 8
        if (id == "fmt " && body + 16 <= bytes.size) {
            val channels = b.getShort(body + 2).toInt()
            rate = b.getInt(body + 4)
            if (channels != 1 || b.getShort(body + 14).toInt() != 16 || rate !in 8_000..48_000)
                throw ProviderError("the voice wrote audio that is not 16-bit mono")
        } else if (id == "data") {
            if (rate == 0 || body + size > bytes.size) unreadable() // no format, or a chunk larger than the file
            return Wav(rate, bytes.copyOfRange(body, (body + size).toInt()))
        }
        at = (body + size + (size and 1)).coerceAtMost(bytes.size.toLong()).toInt() // chunks are word aligned
    }
    unreadable()
}

/** The samples at the player's 16 kHz, by linear interpolation. */
fun resampled(wav: Wav): ByteArray {
    if (wav.rate == RATE) return wav.pcm
    val src = ByteBuffer.wrap(wav.pcm).order(ByteOrder.LITTLE_ENDIAN).asShortBuffer()
    val n =
        (src.limit().toLong() * RATE / wav.rate)
            .coerceIn(0, Int.MAX_VALUE / 2L)
            .toInt() // rate is 8..48 kHz: n <= 2 x samples
    val out = ByteBuffer.allocate(n * 2).order(ByteOrder.LITTLE_ENDIAN)
    for (i in 0 until n) {
        val pos = i.toDouble() * wav.rate / RATE
        val i0 = pos.toInt()
        val a = src.get(i0).toInt()
        val c = src.get(minOf(i0 + 1, src.limit() - 1)).toInt()
        out.putShort((a + (c - a) * (pos - i0)).toInt().toShort())
    }
    return out.array()
}

/** TextToSpeech ranges (start, end, frame) as (ms from the sentence's start, characters heard by then). */
fun rangeTimings(ranges: List<Triple<Int, Int, Int>>, rate: Int) = ranges.map { (start, _, frame) ->
    (frame * 1000L / rate).toInt() to start
}

class VoiceInfo(val name: String, val tag: String, val installed: Boolean)

/** The voice named, else the first installed one speaking Korean (never the platform's default voice). */
fun pickVoice(voices: List<VoiceInfo>, name: String?): String {
    val found = voices.firstOrNull {
        it.installed &&
            (if (name != null) it.name == name else it.tag.replace('_', '-').equals(LANGUAGE, ignoreCase = true))
    }
    return found?.name ?: throw ProviderError(if (name != null) "voice '$name' is not installed" else NO_KOREAN_VOICE)
}

/** The first recognition service (package to class) that is not `own`: Clark's own service recognizes nothing. */
fun pickRecognizer(services: List<Pair<String, String>>, own: String) = services.firstOrNull { it.first != own }

/** Whether a list of language tags (as a recognizer or the language-details broadcast reports them) has Korean. */
fun speaksKorean(tags: Collection<String>?) =
    tags.orEmpty().any { it.substringBefore('-').substringBefore('_').equals("ko", ignoreCase = true) }

// --- STT

/**
 * The phone's SpeechRecognizer on the microphone audio the device already reads (`EXTRA_AUDIO_SOURCE`, a pipe); the
 * on-device recognizer when the phone has one, else the system's default. It is used on the main thread only; `feed`
 * queues the audio for a writer thread, so the voice loop never waits on a pipe nobody reads.
 */
class SystemStt(private val context: Context, private val events: SttEvents) : Stt {
    override val name = "system"
    private val main = mainHandler()
    private val audio = LinkedBlockingQueue<ByteArray>()
    @Volatile private var sink: OutputStream? = null // the write end of the current round's pipe
    private var recognizer: SpeechRecognizer? = null // main thread only, with the next two
    private var reading: ParcelFileDescriptor? = null // the recognizer's end: closed by us once the round is over
    private var closed = false
    @Volatile private var ready: CompletableFuture<Unit>? = null // done by the first onReadyForSpeech

    private fun intent() =
        Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
            .putExtra(RecognizerIntent.EXTRA_LANGUAGE, LANGUAGE)
            .putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, true)
            .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_SAMPLING_RATE, RATE)
            .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_ENCODING, AudioFormat.ENCODING_PCM_16BIT)
            .putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE_CHANNEL_COUNT, 1)

    private val listener =
        object : RecognitionListener {
            private fun text(results: Bundle?) =
                results?.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)?.firstOrNull()

            override fun onResults(results: Bundle?) {
                if (closed) return
                text(results)?.let(events.final)
                nextRound()
            }

            override fun onPartialResults(partialResults: Bundle?) {
                if (!closed) text(partialResults)?.let(events.partial)
            }

            override fun onError(error: Int) {
                if (closed) return
                // Nothing was said (or nothing matched): the next round. Anything else is the provider failing.
                if (error == SpeechRecognizer.ERROR_NO_MATCH || error == SpeechRecognizer.ERROR_SPEECH_TIMEOUT)
                    nextRound()
                else events.failed(ProviderError("recognizer error $error"))
            }

            override fun onReadyForSpeech(params: Bundle?) {
                ready?.complete(Unit)
            }

            override fun onBeginningOfSpeech() {}

            override fun onRmsChanged(rmsdB: Float) {}

            override fun onBufferReceived(buffer: ByteArray?) {}

            override fun onEndOfSpeech() {}

            override fun onEvent(eventType: Int, params: Bundle?) {}
        }

    /** Connects (blocking): throws when no Korean recognizer is there. `token` is unused. */
    override fun start(token: EntryToken?) {
        val ready = CompletableFuture<Unit>().also { this.ready = it }
        main.post {
            try {
                open(ready)
            } catch (e: Throwable) {
                release()
                ready.completeExceptionally(e)
            }
        }
        ready.await("the speech recognizer") { main.post(::release) }
        thread(name = "clark-system-stt", isDaemon = true) { // ends with the STOP mark `close` queues
            while (true) {
                val pcm = audio.take()
                if (pcm === STOP) break
                try {
                    sink?.write(pcm)
                } catch (_: IOException) { // the round ended under it: the audio of the gap is not recognized
                }
            }
        }
    }

    private fun open(ready: CompletableFuture<Unit>) {
        val r =
            if (SpeechRecognizer.isOnDeviceRecognitionAvailable(context)) {
                Log.i(TAG, "system STT: the on-device recognizer")
                SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
            } else {
                Log.i(TAG, "system STT: no on-device recognizer, the phone's default one (it may use the network)")
                // never Clark's own recognition service (it recognizes nothing): another one, or none
                val services =
                    context.packageManager.queryIntentServices(Intent(RecognitionService.SERVICE_INTERFACE), 0).map {
                        it.serviceInfo.packageName to it.serviceInfo.name
                    }
                val (pkg, cls) =
                    pickRecognizer(services, context.packageName)
                        ?: throw ProviderError("This phone has no speech recognition service besides Clark's own.")
                SpeechRecognizer.createSpeechRecognizer(context, ComponentName(pkg, cls))
            }
        recognizer = r
        r.setRecognitionListener(listener)
        // Korean must be there before a round starts; the round's onReadyForSpeech completes `ready` (the listener).
        fun fail(e: Throwable) {
            release()
            ready.completeExceptionally(e)
        }
        fun korean(ok: Boolean) {
            if (!ok) return fail(ProviderError(NO_KOREAN_RECOGNIZER))
            try {
                round()
            } catch (e: Exception) {
                fail(e)
            }
        }
        r.checkRecognitionSupport(
            intent(),
            context.mainExecutor,
            object : RecognitionSupportCallback {
                override fun onSupportResult(support: RecognitionSupport) =
                    korean(speaksKorean(support.installedOnDeviceLanguages + support.onlineLanguages))

                override fun onError(error: Int) { // a service without the check: its language details, by broadcast
                    val details =
                        RecognizerIntent.getVoiceDetailsIntent(context)
                            ?: return fail(
                                ProviderError("The speech recognizer cannot say which languages it knows ($error).")
                            )
                    context.sendOrderedBroadcast(
                        details,
                        null,
                        object : BroadcastReceiver() {
                            override fun onReceive(c: Context, i: Intent) =
                                korean(
                                    speaksKorean(
                                        getResultExtras(true)
                                            .getStringArrayList(RecognizerIntent.EXTRA_SUPPORTED_LANGUAGES)
                                    )
                                )
                        },
                        main,
                        Activity.RESULT_OK,
                        null,
                        null,
                    )
                }
            },
        )
    }

    /** A round after a result or an error: a failure here is the provider failing, never a crash. */
    private fun nextRound() {
        try {
            round()
        } catch (e: Exception) {
            events.failed(ProviderError("the recognizer could not start a round"))
        }
    }

    /** The next listening round on a new pipe; the audio fed from here on goes to it. Main thread. */
    private fun round() {
        val r = recognizer ?: return
        val (read, write) = ParcelFileDescriptor.createPipe().let { it[0] to it[1] }
        val before = sink
        sink = ParcelFileDescriptor.AutoCloseOutputStream(write)
        before?.close() // closed audio ends the round it was feeding
        reading?.close()
        reading = read
        r.startListening(intent().putExtra(RecognizerIntent.EXTRA_AUDIO_SOURCE, read))
    }

    override fun feed(pcm: ByteArray) {
        audio.put(pcm)
    }

    override fun renew(token: EntryToken) {}

    /** Everything released, on the main thread; safe to call again. */
    private fun release() {
        closed = true
        recognizer?.destroy()
        recognizer = null
        sink?.close()
        sink = null
        reading?.close()
        reading = null
    }

    override fun close() {
        audio.put(STOP)
        main.post(::release)
    }

    private companion object {
        val STOP = ByteArray(0)
    }
}

// --- TTS

/**
 * TextToSpeech, one WAV per sentence through `synthesizeToFile` in the cache folder: read into one chunk (at the
 * player's 16 kHz) with the engine's ranges as timings, and the file deleted. With no engine timing the sentence has
 * none. The engine's text is never passed on, only a kind.
 */
class SystemTts(private val context: Context, private val entry: ProviderEntry) : Tts {
    override val name = "system"
    private val main = mainHandler()
    private val jobs = ConcurrentHashMap<String, Job>() // utterance id -> the sentence waiting for its audio
    private val ids = AtomicInteger()
    @Volatile private var engine: TextToSpeech? = null

    private class Job(val file: File, val onChunk: (Chunk) -> Unit, val onEnd: (ProviderError?) -> Unit) {
        val ranges = CopyOnWriteArrayList<Triple<Int, Int, Int>>()
    }

    private val listener =
        object : UtteranceProgressListener() {
            override fun onStart(utteranceId: String) {}

            override fun onRangeStart(utteranceId: String, start: Int, end: Int, frame: Int) {
                jobs[utteranceId]?.ranges?.add(Triple(start, end, frame))
            }

            override fun onDone(utteranceId: String) {
                val job = jobs.remove(utteranceId) ?: return
                try {
                    val wav = parseWav(job.file.readBytes())
                    val pcm = resampled(wav)
                    if (pcm.isNotEmpty()) job.onChunk(Chunk(pcm, rangeTimings(job.ranges.toList(), wav.rate)))
                    job.onEnd(null)
                } catch (e: ProviderError) {
                    job.onEnd(e)
                } catch (e: Throwable) { // never a sentence left without its end (the chain falls back)
                    job.onEnd(ProviderError("the synthesized audio could not be read"))
                } finally {
                    job.file.delete()
                }
            }

            @Deprecated("Deprecated in Java")
            override fun onError(utteranceId: String) = onError(utteranceId, TextToSpeech.ERROR)

            override fun onError(utteranceId: String, errorCode: Int) =
                end(utteranceId, ProviderError("synthesis error $errorCode"))

            override fun onStop(utteranceId: String, interrupted: Boolean) = end(utteranceId, null)
        }

    /** Ends the sentence once, whoever comes first. */
    private fun end(id: String, error: ProviderError?) {
        val job = jobs.remove(id) ?: return
        job.file.delete()
        job.onEnd(error)
    }

    /**
     * Connects (blocking): throws when the engine does not start or no Korean voice is installed. `token` is unused.
     */
    override fun start(token: EntryToken?) {
        context.cacheDir.listFiles { f -> f.name.startsWith(FILE_PREFIX) }?.forEach { it.delete() } // an earlier run's
        val ready = CompletableFuture<Unit>()
        main.post {
            try {
                engine =
                    TextToSpeech(context) { status ->
                        try {
                            val e = engine!!
                            if (status != TextToSpeech.SUCCESS)
                                throw ProviderError("the speech engine did not start ($status)")
                            val voices = e.voices.orEmpty()
                            val picked =
                                pickVoice(
                                    voices.map {
                                        VoiceInfo(
                                            it.name,
                                            it.locale.toLanguageTag(),
                                            TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED !in it.features,
                                        )
                                    },
                                    entry.voice,
                                )
                            e.voice = voices.first { it.name == picked }
                            e.setOnUtteranceProgressListener(listener)
                            ready.complete(Unit)
                        } catch (e: Throwable) {
                            shutdown()
                            ready.completeExceptionally(e)
                        }
                    }
            } catch (e: Throwable) {
                shutdown()
                ready.completeExceptionally(e)
            }
        }
        ready.await("the speech engine") { main.post(::shutdown) }
    }

    override fun say(seq: Int, text: String, onChunk: (Chunk) -> Unit, onEnd: (ProviderError?) -> Unit) {
        val e = engine ?: return onEnd(ProviderError("the speech engine is not running"))
        val id = "$FILE_PREFIX${ids.incrementAndGet()}"
        val job = Job(File(context.cacheDir, "$id.wav"), onChunk, onEnd)
        jobs[id] = job
        if (e.synthesizeToFile(text, Bundle(), job.file, id) != TextToSpeech.SUCCESS) {
            end(id, ProviderError("the speech engine refused the sentence"))
        }
    }

    /** Cut-in: what is being said stops and the sentences in progress end. */
    override fun cancel() {
        engine?.stop()
        for (id in jobs.keys.toList()) end(id, null)
    }

    override fun renew(token: EntryToken) {}

    private fun shutdown() {
        engine?.shutdown()
        engine = null
    }

    override fun close() {
        engine?.stop()
        for (id in jobs.keys.toList()) end(id, ProviderError("closed"))
        main.post(::shutdown)
    }

    private companion object {
        const val FILE_PREFIX = "clark-system-tts-"
    }
}
