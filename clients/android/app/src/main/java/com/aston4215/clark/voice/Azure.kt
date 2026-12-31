package com.aston4215.clark.voice

import com.aston4215.clark.AZURE_SEGMENTATION_SILENCE_MS
import com.aston4215.clark.EntryToken
import com.aston4215.clark.ProviderEntry
import com.microsoft.cognitiveservices.speech.CancellationErrorCode
import com.microsoft.cognitiveservices.speech.CancellationReason
import com.microsoft.cognitiveservices.speech.Connection
import com.microsoft.cognitiveservices.speech.PropertyId
import com.microsoft.cognitiveservices.speech.ResultReason
import com.microsoft.cognitiveservices.speech.SpeechConfig
import com.microsoft.cognitiveservices.speech.SpeechRecognizer
import com.microsoft.cognitiveservices.speech.SpeechSynthesisCancellationDetails
import com.microsoft.cognitiveservices.speech.SpeechSynthesisOutputFormat
import com.microsoft.cognitiveservices.speech.SpeechSynthesizer
import com.microsoft.cognitiveservices.speech.audio.AudioConfig
import com.microsoft.cognitiveservices.speech.audio.AudioInputStream
import com.microsoft.cognitiveservices.speech.audio.PushAudioInputStream
import java.util.concurrent.Executors
import java.util.concurrent.Future
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.atomic.AtomicInteger

/*
 * Azure Speech through its Android SDK (com.microsoft.cognitiveservices.speech:client-sdk 1.53.1), as
 * clients/windows/src/clark/device/cloud.py. Checked with javap on the AAR's classes.jar and the SDK's Java reference
 * (https://learn.microsoft.com/en-us/java/api/com.microsoft.cognitiveservices.speech): `SpeechConfig.fromAuthorizationToken`,
 * `PropertyId.Speech_SegmentationSilenceTimeoutMs`, a push stream (`AudioInputStream.createPushStream()`, 16 kHz
 * 16-bit mono by default), `recognizing` / `recognized` / `canceled`, `setAuthorizationToken` on the running recognizer
 * and synthesizer, `Raw16Khz16BitMonoPcm`, the synthesizer's `Synthesizing` chunks and `WordBoundary` (audio offset and
 * duration in 100 ns ticks, text offset and word length in characters). No keyed call was made.
 */

private const val AZURE_LANGUAGE = "ko-KR"

fun azureConfig(entry: ProviderEntry, token: EntryToken): SpeechConfig =
    SpeechConfig.fromAuthorizationToken(token.token, token.region).apply {
        speechRecognitionLanguage = AZURE_LANGUAGE
        setProperty(PropertyId.Speech_SegmentationSilenceTimeoutMs, AZURE_SEGMENTATION_SILENCE_MS.toString())
        entry.voice?.let { speechSynthesisVoiceName = it }
        setSpeechSynthesisOutputFormat(SpeechSynthesisOutputFormat.Raw16Khz16BitMonoPcm)
    }

/** Refused: authentication, or Forbidden (a free key out of quota). Every code goes to the next entry at once. */
fun azureError(code: CancellationErrorCode) =
    ProviderError(
        "canceled ${code.name}",
        refused = code == CancellationErrorCode.AuthenticationFailure || code == CancellationErrorCode.Forbidden,
    )

/** An Azure word boundary as (ms from the sentence start when the word has played, characters heard by then). */
fun azureWordTiming(audioOffsetTicks: Long, durationTicks: Long, textOffset: Long, wordLength: Long) =
    ((audioOffsetTicks + durationTicks + 5_000) / 10_000).toInt() to (textOffset + wordLength).toInt()

class AzureStt(private val entry: ProviderEntry, private val events: SttEvents) : Stt {
    override val name = "azure"
    private var push: PushAudioInputStream? = null
    private var recognizer: SpeechRecognizer? = null
    override var region: String? = null
        private set

    override fun start(token: EntryToken?) {
        val config = azureConfig(entry, token!!) // an Azure entry is never started without its token
        region = token.region
        val push = AudioInputStream.createPushStream().also { push = it }
        val recognizer = SpeechRecognizer(config, AudioConfig.fromStreamInput(push)).also { recognizer = it }
        // The SDK calls these on its own threads; the device posts them to its loop.
        recognizer.recognizing.addEventListener { _, e -> events.partial(e.result.text) }
        recognizer.recognized.addEventListener { _, e ->
            if (e.result.reason == ResultReason.RecognizedSpeech) events.final(e.result.text)
        }
        recognizer.canceled.addEventListener { _, e ->
            if (e.reason == CancellationReason.Error) events.failed(azureError(e.errorCode))
        }
        recognizer.startContinuousRecognitionAsync().get()
    }

    override fun feed(pcm: ByteArray) {
        push?.write(pcm)
    }

    /** The SDK's documented renewal: the running recognizer takes the fresh token (it is not restarted). */
    override fun renew(token: EntryToken) {
        recognizer?.authorizationToken = token.token
    }

    override fun close() {
        push?.close()
        recognizer?.let {
            it.stopContinuousRecognitionAsync().get()
            it.close()
        }
    }
}

/**
 * Whose turn it is on the synthesizer, whose events carry no sentence of ours. A sentence asked for at generation
 * `asked()` gets its queue from `begin`; `cancel` moves to a new generation and ends the sentence being said. `begin`
 * and `cancel` hold one lock, so either the cut sees the sentence (and ends it) or the sentence sees the cut (and never
 * starts): a sentence is never left waiting for an end that was dropped. Events go only to the current generation's
 * queue, so a stopped synthesis's late events reach no sentence.
 */
internal class AzureTurns {
    object End

    private val generation = AtomicInteger()
    @Volatile private var current: Pair<Int, LinkedBlockingQueue<Any>>? = null

    fun asked() = generation.get()

    /** The queue for a sentence asked for at `asked`, or null when a cut came before its turn. */
    @Synchronized
    fun begin(asked: Int): LinkedBlockingQueue<Any>? {
        if (generation.get() != asked) return null
        return LinkedBlockingQueue<Any>().also { current = asked to it }
    }

    /** Whether no cut came since the sentence's turn was asked for at `asked`. */
    fun live(asked: Int) = generation.get() == asked

    fun put(item: Any) {
        current?.let { (asked, items) -> if (asked == generation.get()) items.put(item) }
    }

    /** Ends every sentence asked for so far; true when one was being said (its synthesis is to be stopped). */
    @Synchronized
    fun cancel(): Boolean {
        generation.incrementAndGet()
        val turn = current ?: return false
        turn.second.put(End)
        return true
    }

    /** Closed after a failure: a sentence ended by it ends with an error, so the next entry says it. */
    @Volatile
    var closed = false
        private set

    /** As `cancel`, but every sentence still on it, the one being said and those waiting, ends with an error. */
    @Synchronized
    fun close() {
        closed = true
        generation.incrementAndGet()
        current?.second?.put(ProviderError("closed"))
    }

    fun done() {
        current = null
    }
}

class AzureTts(private val entry: ProviderEntry) : Tts {
    override val name = "azure"
    private var synth: SpeechSynthesizer? = null
    private var connection: Connection? = null // held for the synthesizer's life
    override var region: String? = null
        private set

    private val worker = Executors.newSingleThreadExecutor { Thread(it, "clark-azure-tts") } // one sentence at a time
    private val turns = AzureTurns()
    @Volatile private var stopping: Future<Void>? = null // the next sentence starts once a stop has finished

    override fun start(token: EntryToken?) {
        val config = azureConfig(entry, token!!) // an Azure entry is never started without its token
        region = token.region
        val synth = SpeechSynthesizer(config, null as AudioConfig?).also { synth = it } // to memory
        synth.Synthesizing.addEventListener { _, e -> turns.put(Chunk(e.result.audioData)) }
        synth.WordBoundary.addEventListener { _, e ->
            if (e.textOffset >= 0) turns.put(azureWordTiming(e.audioOffset, e.duration, e.textOffset, e.wordLength))
        }
        synth.SynthesisCompleted.addEventListener { _, _ -> turns.put(AzureTurns.End) }
        synth.SynthesisCanceled.addEventListener { _, e ->
            val details = SpeechSynthesisCancellationDetails.fromResult(e.result)
            if (details.reason != CancellationReason.CancelledByUser)
                turns.put(azureError(details.errorCode)) // ours: no failure
        }
        // Connects now, not at the first sentence (Microsoft's latency guide); its argument matters only to
        // recognizers. `Connection.fromSpeechSynthesizer` and `openConnection(boolean)`: javap on SDK 1.53.1.
        connection = Connection.fromSpeechSynthesizer(synth).also { it.openConnection(true) }
    }

    override fun say(seq: Int, text: String, onChunk: (Chunk) -> Unit, onEnd: (ProviderError?) -> Unit) {
        val asked = turns.asked()
        worker.execute {
            try {
                // Read under the cut's lock: a cut that ended the sentence before has recorded its stop by then.
                val stop = synchronized(turns) { stopping.also { stopping = null } }
                // A stop that failed still ended that synthesis's turn: it must not fail every later sentence.
                runCatching { stop?.get() }
                // cut before its turn; closed (it failed): the next entry says it
                val items =
                    turns.begin(asked) ?: return@execute onEnd(if (turns.closed) ProviderError("closed") else null)
                synth!!.StartSpeakingTextAsync(text).get()
                // Cut while starting: that stop may have come before the synthesis began, so stop it again now.
                if (!turns.live(asked)) synchronized(turns) { stopping = synth!!.StopSpeakingAsync() }
                var timings = mutableListOf<Pair<Int, Int>>()
                while (true) {
                    when (val item = items.take()) {
                        AzureTurns.End -> break
                        is ProviderError -> return@execute onEnd(item)
                        is Chunk ->
                            if (item.pcm.isNotEmpty()) {
                                onChunk(Chunk(item.pcm, timings))
                                timings = mutableListOf()
                            }
                        is Pair<*, *> -> timings += item.first as Int to item.second as Int
                    }
                }
                if (timings.isNotEmpty()) onChunk(Chunk(ByteArray(0), timings))
                onEnd(null)
            } catch (e: Throwable) { // never the SDK's text: it may quote a token
                onEnd(ProviderError(e::class.simpleName ?: "failed"))
            } finally {
                turns.done()
            }
        }
    }

    override fun cancel() {
        synchronized(turns) { if (turns.cancel()) stopping = synth?.StopSpeakingAsync() }
    }

    override fun renew(token: EntryToken) {
        synth?.authorizationToken = token.token
    }

    /** Every sentence still on it ends with an error, never as said (D-I1); the worker still runs those queued. */
    override fun close() {
        turns.close()
        worker.shutdown()
        synth?.let {
            it.StopSpeakingAsync().get()
            connection?.close()
            it.close()
        }
    }
}
