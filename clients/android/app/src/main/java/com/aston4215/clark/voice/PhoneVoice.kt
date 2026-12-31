package com.aston4215.clark.voice

import android.content.Context
import com.aston4215.clark.About
import com.aston4215.clark.BinaryFrame
import com.aston4215.clark.CutIn
import com.aston4215.clark.DeviceMessage
import com.aston4215.clark.EntryToken
import com.aston4215.clark.FRAME_MS
import com.aston4215.clark.Heard
import com.aston4215.clark.LOCAL_PAUSE_MS
import com.aston4215.clark.LinkMessage
import com.aston4215.clark.PRE_LISTEN_MS
import com.aston4215.clark.PRE_SPEECH_MS
import com.aston4215.clark.ProviderEntry
import com.aston4215.clark.ProviderFailed
import com.aston4215.clark.Say
import com.aston4215.clark.SayLocal
import com.aston4215.clark.SpeechEnded
import com.aston4215.clark.SpeechStarted
import com.aston4215.clark.Stop
import com.aston4215.clark.TOKEN_MARGIN_SECONDS
import com.aston4215.clark.TalkEnd
import com.aston4215.clark.TalkEnded
import com.aston4215.clark.TalkMoved
import com.aston4215.clark.TalkStart
import com.aston4215.clark.TalkWanted
import com.aston4215.clark.Tokens
import com.aston4215.clark.TokensWanted
import com.aston4215.clark.TtsUsing
import com.aston4215.clark.UTTERANCE_KEEP_MS
import com.aston4215.clark.Utterance
import java.time.OffsetDateTime
import java.util.concurrent.Executor
import java.util.concurrent.Executors
import java.util.concurrent.ScheduledExecutorService
import java.util.concurrent.ScheduledFuture
import java.util.concurrent.TimeUnit

/**
 * A provider failed; the device goes to the next entry, never the same one again. `refused`: its token or account was
 * refused (a new token is asked for). `idle`: it closed between two sentences, so nothing asked of it failed: the same
 * entry is opened again, once a sentence. Both as the Windows twin. The message is a kind, never a provider's text.
 */
class ProviderError(why: String, val refused: Boolean = false, val idle: Boolean = false) : Exception(why)

/**
 * TTS audio of one sentence (16 kHz s16le mono); `timings`: (ms from the sentence's start, characters heard by then).
 */
class Chunk(val pcm: ByteArray, val timings: List<Pair<Int, Int>> = emptyList())

/** An STT client's events, from any thread. */
class SttEvents(val partial: (String) -> Unit, val final: (String) -> Unit, val failed: (ProviderError) -> Unit)

/** What an STT and a TTS client share: `start` connects (blocking; throws when it cannot). */
interface Provider {
    val name: String
    /** Its token is spent when it connects (ElevenLabs): a new one is asked for at once. */
    val singleUse: Boolean
        get() = false

    /** The Azure region of the running stream, which a token for another region cannot renew; null for the others. */
    val region: String?
        get() = null

    fun start(token: EntryToken?)

    /** A fresh token for a client that keeps one (Azure); a single-use one is spent at `start`. */
    fun renew(token: EntryToken)

    fun close()
}

/** STT: `feed` takes 16 kHz s16le mono. */
interface Stt : Provider {
    fun feed(pcm: ByteArray)
}

/** TTS: `say` reports its chunks and then one `onEnd` (null when the sentence ended), from any thread. */
interface Tts : Provider {
    fun say(seq: Int, text: String, onChunk: (Chunk) -> Unit, onEnd: (ProviderError?) -> Unit)

    /** Drops what is being said: the sentences in progress end. */
    fun cancel()
}

/** The phone's side of a conversation: the microphone, Silero VAD, the player and the earphones state. */
interface Audio {
    /** Throws when the microphone cannot be opened; `onLost` when it is taken away. Any thread. */
    fun startMic(onFrame: (ByteArray) -> Unit, onLost: () -> Unit)

    fun stopMic()

    /** A new conversation's VAD state; loads the model the first time (throws when it cannot). */
    fun resetVad()

    fun speech(pcm: ByteArray): Boolean

    fun play(seq: Int, rate: Int, pcm: ByteArray, timings: List<Pair<Int, Int>>, local: Boolean)

    /** All of `seq`'s audio was handed to `play`: the player reports it done once played. */
    fun complete(seq: Int)

    fun clear()

    fun stopPlayback()

    fun earphones(): Boolean

    /** Other apps' media ducks while a conversation holds the focus (D-DO); `releaseFocus` gives it back. */
    fun holdFocus()

    fun releaseFocus()
}

fun hasWord(text: String) = text.any { it.isLetterOrDigit() }

private const val BYTES_PER_MS = RATE * 2 / 1000

/**
 * A voice conversation on the phone, rule for rule the Windows `DeviceVoice`
 * (clients/windows/src/clark/device/voice.py): the same token rules (a Tokens with `answers` changes only the positions
 * it names, one without is a full round; single-use spent and replaced, refreshed TOKEN_MARGIN_SECONDS early, a refused
 * one dropped and asked for again; at TalkStart a missing or nearly expired one is asked for and its entry started on
 * the answer, D-CX), the same speech signals (SpeechStarted at every onset, SpeechEnded after LOCAL_PAUSE_MS of
 * silence), the same fallback to the next entry (never the same one again; a new problem sent as ProviderFailed) with
 * the utterance replayed since its onset (and PRE_SPEECH_MS before it; at most UTTERANCE_KEEP_MS), the same cut-in and
 * Heard rules, and nothing sent when the link drops. The refresh is also recomputed at every message: a scheduled one
 * does not run in deep sleep.
 *
 * Pre-listen (voice latency 3-A): the side key (`talkKey`) sends TalkWanted and opens the microphone at once, keeping
 * its frames (at most PRE_LISTEN_MS) in memory, sent nowhere. The TalkStart that follows takes that microphone over and
 * replays the kept frames through `micFrame`, then the live ones; with no TalkStart within PRE_LISTEN_MS, or when the
 * link drops, the microphone closes and the frames are dropped. Windows mirrors it with the Copilot key held
 * (`DeviceVoice`).
 *
 * Everything runs on one thread (`loop`), as the Windows app's event loop: messages, frames, provider events and player
 * positions are posted to it. Provider connections run on `io`.
 */
class PhoneVoice(
    private val send: (DeviceMessage) -> Boolean, // false: not queued (the link is down)
    private val sendFrame: (ByteArray) -> Unit,
    private val audio: Audio,
    context: Context? = null, // the `system` provider's; without it no system entry is usable
    private val stt: Map<String, (ProviderEntry, SttEvents) -> Stt> =
        mapOf("elevenlabs" to { e, ev -> ElevenLabsStt(e, ev) }, "azure" to ::AzureStt) +
            listOfNotNull(context?.let { "system" to { _: ProviderEntry, ev: SttEvents -> SystemStt(it, ev) } }),
    private val tts: Map<String, (ProviderEntry) -> Tts> =
        mapOf("elevenlabs" to { e -> ElevenLabsTts(e) }, "azure" to ::AzureTts) +
            listOfNotNull(context?.let { "system" to { e: ProviderEntry -> SystemTts(it, e) } }),
    private val log: (String, Throwable?) -> Unit,
    private val loop: ScheduledExecutorService = Executors.newSingleThreadScheduledExecutor {
        Thread(it, "clark-voice")
    },
    private val io: Executor = Executors.newCachedThreadPool(),
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    private val wall: () -> Long = System::currentTimeMillis,
    private val onCall: (String?) -> Unit =
        {}, // a call's talk opened (its call id) or ended (null), as on_call on Windows
    private val onShow: (Talking?) -> Unit = {}, // what the talk screens draw, at every change (TalkNow)
    private val onLevel: (Float) -> Unit = {}, // the microphone's sound while Clark is silent
    private val onNoTalk: (why: String) -> Unit = {}, // the owner asked for a talk and none comes
) {
    private class Sentence(val messageId: String, val rate: Int, val local: Boolean, val text: String = "") {
        val pieces = mutableListOf<Chunk>()
        var complete = false // all of its audio is here
        var failed = false // its provider failed after some of it played: only that part is ever said
        var speaking: Tts? = null // the provider saying it
        var reopened = false // a provider closed for idleness was opened again for it: not a second time
        var fed = 0 // pieces handed to the player since it last (re)started
        var fedBytes = 0
        var played = false // handed to the player at all since it last (re)started
        var completed = false // the player was told it is complete
        var heard = 0 // characters reported
        var tts: String? = if (local) "local" else null // the provider that played it
    }

    private var tokens = mutableMapOf("stt" to mutableListOf<EntryToken?>(), "tts" to mutableListOf())
    private val pending = mutableListOf<Pair<String, Int>>() // TokensWanted positions not answered yet, oldest first
    private val waiting = mutableMapOf<Pair<String, Int>, MutableList<() -> Unit>>() // starts waiting on an answer
    private var refreshing: ScheduledFuture<*>? = null
    // (kind, entry position, or null for the kind as a whole) -> its current problem, until it works again
    private val problems = mutableMapOf<Pair<String, Int?>, String>()
    private var talk: TalkStart? = null
    private var moved: TalkMoved? = null // the talk asked for here is heard on another device
    private var movedSince = 0L
    private var asked = false // a talk was asked for here and has not come
    private var left =
        false // the owner ended it before it came: until the next `talkKey` it is ended wherever it opens

    private var sttNow: Stt? = null
    private var ttsNow: Tts? = null
    private var sttAt = -1
    private var ttsAt = -1
    private var localStt = false
    private var ttsReady = false
    private val sentences = sortedMapOf<Int, Sentence>()
    private var paused = false
    private var ownerSpeaking = false // VAD: from onset to LOCAL_PAUSE_MS of silence
    private var silenceMs = 0
    private var word = false // a word was recognized since the onset
    private val pre = ArrayDeque<ByteArray>()
    private var utterance: ArrayDeque<ByteArray>? = null // cloud STT: the audio since the onset, until the final text
    private var lastSpeech = 0L
    private var speechEnd: Long? = null // the last utterance's end, until its first sound
    private var micSeq = 0L
    private var muted = false // the owner's Mute: the microphone's frames go on as silence
    private var speaking = false // Clark's audio is being played now
    private var line: String? = null // the sentence that played last
    private var since = 0L // the conversation's start, wall clock
    private var shown: Talking? = null

    /** The microphone opened at the side key, before any TalkStart; `owner` is the conversation that took it over. */
    private class PreListen {
        val frames = ArrayDeque<ByteArray>()
        var owner: TalkStart? = null
        var drop: ScheduledFuture<*>? = null
    }

    private var preListen: PreListen? = null

    private fun reset() {
        sttNow = null
        ttsNow = null
        sttAt = -1
        ttsAt = -1
        localStt = false
        ttsReady = false
        sentences.clear()
        paused = false
        ownerSpeaking = false
        silenceMs = 0
        word = false
        pre.clear()
        utterance = null
        lastSpeech = 0
        speechEnd = null
        micSeq = 0
        muted = false
        speaking = false
        line = null
    }

    /** Tells the screens what changed, after every task on the loop. */
    private fun show() {
        val state =
            when {
                speaking -> "speaking"
                paused -> "paused"
                sttNow == null && !localStt -> "connecting" // nothing hears the owner yet, or a fallback starts
                muted -> "muted"
                else -> "listening"
            }
        val now =
            talk?.let { Talking(it.conversationId, it.callId, since, state, muted, line) }
                ?: moved?.let { Talking(it.conversationId, it.callId, movedSince, "moved", false, null, it.deviceName) }
        if (now != shown) {
            shown = now
            onShow(now)
        }
    }

    // --- from the link and the player (any thread)

    /** Every message also catches the refresh up: a scheduled one does not run while the phone sleeps. */
    fun handle(message: LinkMessage) = post {
        receive(message)
        refresh()
    }

    /** A binary frame from the link: local TTS audio. A malformed one is logged, as any failure here. */
    fun audioFrame(data: ByteArray) = post {
        val (kind, seq, pcm) = BinaryFrame.unpack(data)
        val sentence = sentences[seq.toInt()]
        if (kind == BinaryFrame.TTS && sentence != null && sentence.local) {
            sentence.pieces += Chunk(pcm)
            pump()
        }
    }

    /** The link dropped: `voice` closes the conversation itself; tokens asked for are asked again on the next. */
    fun linkLost() = post {
        pending.clear()
        waiting.clear() // their conversation ends here
        unmove() // if it still goes on, `voice` says so again on the next link
        if (talk != null) end() else dropPreListen("the link dropped")
    }

    /**
     * The side key, or a talk [about] an alarm or a missed call: asks `voice` for a conversation and, when that was
     * queued and none is open or pre-listening, opens the microphone now, so what the owner says while the conversation
     * starts is not lost. Any thread.
     */
    fun talkKey(about: About? = null) = post {
        if (!send(TalkWanted(about))) {
            onNoTalk("Not connected to Clark.")
            return@post log("a talk was asked for: the link is down, no conversation", null)
        }
        left = false
        if (talk != null || moved != null || preListen != null) return@post
        asked = true
        val listen = PreListen()
        try {
            // frames come on the audio thread; the owner is read on the loop, where it is set
            audio.startMic({ pcm -> post { preFrame(listen, pcm) } }, { post { preLost(listen) } })
        } catch (e: Exception) {
            return@post log("the microphone did not open at the side key: ${e::class.simpleName}", e)
        }
        preListen = listen
        listen.drop =
            loop.schedule(
                {
                    post {
                        if (preListen === listen) {
                            dropPreListen("no conversation came")
                            onNoTalk("Clark's voice did not answer.")
                        }
                    }
                },
                PRE_LISTEN_MS.toLong(),
                TimeUnit.MILLISECONDS,
            )
    }

    private fun preFrame(listen: PreListen, pcm: ByteArray) {
        val owner = listen.owner
        if (owner != null) {
            if (talk === owner) micFrame(pcm)
        } else if (preListen === listen) {
            listen.frames.addLast(pcm)
            if (listen.frames.size > PRE_LISTEN_MS / FRAME_MS) listen.frames.removeFirst()
        }
    }

    private fun preLost(listen: PreListen) {
        val owner = listen.owner
        if (owner != null) {
            if (talk === owner) ended("mic")
        } else if (preListen === listen) dropPreListen("the microphone was taken away")
    }

    /**
     * No conversation came: the microphone closes and the kept audio is gone. The app has no error tone: nothing plays.
     */
    private fun dropPreListen(why: String) {
        val listen = preListen ?: return
        preListen = null
        listen.drop?.cancel(false)
        audio.stopMic()
        log("pre-listen dropped: $why", null)
    }

    fun position(position: Position) = post { played(position) }

    /** The owner's Mute on the talk screens (any thread); the conversation's end unmutes. */
    fun mute(on: Boolean) = post { if (talk != null) muted = on }

    /**
     * The owner's End on this device (any thread): `voice` is told, then it closes here, whatever ui-api does. Before
     * the talk came it closes the microphone that waits for it, and the talk ends when it comes.
     */
    fun hangUp() = post {
        val away = moved
        when {
            away != null -> {
                send(TalkEnded(away.conversationId, "owner"))
                unmove()
            }
            talk != null -> ended("owner")
            else -> {
                left = left || asked
                dropPreListen("the owner left")
            }
        }
    }

    /** The player ran dry: until more audio plays Clark is not speaking, though his sentence may go on. */
    fun quiet() = post {
        speaking = false
        onLevel(0f)
    }

    /**
     * The system took the call away (a carrier call, an error): its talk ends as a failed one, so the server rings
     * again.
     */
    fun dropCall() = post { if (talk?.callId != null) ended("error") }

    /** The service stops: the conversation closes without a message, `then` runs on the loop, and the loop ends. */
    fun stop(then: () -> Unit = {}) {
        post {
            refreshing?.cancel(false)
            pending.clear()
            waiting.clear()
            if (talk != null) end() else dropPreListen("the service stopped")
            then()
        }
        loop.shutdown()
    }

    private fun post(block: () -> Unit) {
        try {
            loop.execute {
                try {
                    block()
                    show()
                } catch (e: Throwable) { // a voice failure is logged and never stops the loop
                    log("voice task failed: ${e::class.simpleName}", e)
                }
            }
        } catch (e: java.util.concurrent.RejectedExecutionException) {
            // shut down with the service
        }
    }

    private fun receive(message: LinkMessage) {
        when (message) {
            is Tokens -> tokens(message)
            is TalkStart -> if (!refused(message.conversationId, message.callId)) open(message)
            is TalkMoved -> if (!refused(message.conversationId, message.callId)) moved(message)
            else -> {
                if (message is TalkEnd && message.conversationId == moved?.conversationId) return unmove()
                if (talk == null) return
                when (message) {
                    is TalkEnd -> if (message.conversationId == talk?.conversationId) end()
                    is Say -> {
                        Bench.mark("sentence")
                        sentences[message.seq] = Sentence(message.messageId, RATE, local = false, text = message.text)
                        speak(message.seq)
                    }
                    is SayLocal -> {
                        Bench.mark("sentence")
                        for (s in sentences.values) s.complete = true // every earlier sentence's frames came first
                        sentences[message.seq] =
                            Sentence(message.messageId, message.sampleRate, local = true, text = message.text)
                        pump()
                    }
                    is Stop -> stopPlayback()
                    else -> {}
                }
            }
        }
    }

    // --- tokens

    private fun tokens(message: Tokens) {
        val lists = mapOf("stt" to message.stt, "tts" to message.tts)
        val answers = message.answers
        val answered =
            if (answers != null) { // an answer: only the positions it names change, a null clearing one
                mapOf("stt" to answers.stt, "tts" to answers.tts).flatMap { (kind, positions) ->
                    val held = tokens.getValue(kind)
                    positions.map { i ->
                        while (held.size <= i) held += null // asked before the first full round came
                        held[i] = lists.getValue(kind).getOrNull(i)
                        pending.remove(kind to i)
                        kind to i
                    }
                }
            } else { // a full round (on connect); answers still in flight keep their places
                tokens = lists.mapValues { it.value.toMutableList() }.toMutableMap()
                waiting.keys.toList() // every position is fresh: as good as an answer
            }
        sttNow?.let { renew("stt", it, sttAt) }
        ttsNow?.let { renew("tts", it, ttsAt) }
        for (key in answered) waiting.remove(key)?.forEach { it() }
    }

    /**
     * Azure keeps its token; a stream cannot change its region, so a token for another one ends it (the next entry
     * runs).
     */
    private fun renew(kind: String, provider: Provider, i: Int) {
        val t = token(kind, i) ?: return
        if (provider.region != null && t.region != provider.region)
            failed(kind, provider, ProviderError("region_changed"))
        else provider.renew(t)
    }

    private fun expires(t: EntryToken) = OffsetDateTime.parse(t.expiresAt).toInstant().toEpochMilli()

    /** The token held for position `i`, if it stays valid `marginMs` more. */
    internal fun token(kind: String, i: Int, marginMs: Long = 0): EntryToken? =
        tokens.getValue(kind).getOrNull(i)?.takeIf { expires(it) > wall() + marginMs }

    private fun want(kind: String, i: Int) {
        if (kind to i in pending) return
        // Pending only when queued: a request dropped while the link is down would otherwise wait for an answer
        // that never comes, and the position would never be asked for again.
        if (
            send(
                TokensWanted(
                    if (kind == "stt") listOf(i) else emptyList(),
                    if (kind == "tts") listOf(i) else emptyList(),
                )
            )
        ) {
            pending += kind to i
        }
    }

    /**
     * Asks for position `i` (unless it is asked for already) and runs `then` on the answer, with no bound of ours:
     * `voice` answers every request. False when the link is down: nothing will come.
     */
    private fun ask(kind: String, i: Int, then: () -> Unit): Boolean {
        want(kind, i)
        if (kind to i !in pending) return false
        waiting.getOrPut(kind to i) { mutableListOf() } += then
        return true
    }

    /** Every held token is asked for again TOKEN_MARGIN_SECONDS before it expires; runs for the app's life. */
    private fun refresh() {
        refreshing?.cancel(false)
        val now = wall()
        var next = Long.MAX_VALUE
        for ((kind, held) in tokens) for ((i, t) in held.withIndex()) {
            if (t == null || kind to i in pending) continue
            val at = expires(t) - TOKEN_MARGIN_SECONDS * 1000
            if (at <= now) want(kind, i) else next = minOf(next, at)
        }
        if (next != Long.MAX_VALUE) refreshing = loop.schedule({ post(::refresh) }, next - now, TimeUnit.MILLISECONDS)
    }

    // --- the conversation

    /**
     * The talk that was asked for came after the owner's End: nobody is there. A call was answered, so it is not that
     * talk.
     */
    private fun refused(conversationId: String, callId: String?): Boolean {
        if (callId != null) return false
        asked = false
        if (left) send(TalkEnded(conversationId, "owner"))
        return left
    }

    /** The earphones are elsewhere: this device only shows the talk and can end it. */
    private fun moved(message: TalkMoved) {
        if (talk != null) end()
        dropPreListen("the talk is heard on another device")
        moved = message
        movedSince = wall()
        message.callId?.let(onCall)
    }

    private fun unmove() {
        if (moved?.callId != null) onCall(null)
        moved = null
    }

    private fun open(message: TalkStart) {
        Bench.mark("talk_start")
        moved = null // it came back
        if (talk != null) end()
        talk = message
        since = wall()
        message.callId?.let(onCall)
        try {
            audio.resetVad() // loads Silero at the first conversation
        } catch (e: Throwable) {
            log("voice activity detection did not start: ${e::class.simpleName}", e)
            return ended("error")
        }
        val listen = preListen
        if (listen != null) { // the side key opened the microphone: this conversation takes it over, no second open
            preListen = null
            listen.drop?.cancel(false)
            listen.owner = message
        } else {
            try {
                audio.startMic(
                    { pcm -> post { if (talk === message) micFrame(pcm) } },
                    { post { if (talk === message) ended("mic") } },
                )
            } catch (e: Exception) { // no permission, the microphone type refused, another app holds it
                log("the microphone did not open: ${e::class.simpleName}", e)
                return ended("mic")
            }
        }
        audio.holdFocus()
        listen?.frames?.forEach(::micFrame) // what was said since the key, before any live frame
        start("stt", 0, ask = true)
        start("tts", 0, ask = true)
    }

    private fun ended(reason: String) {
        val current = talk ?: return
        send(TalkEnded(current.conversationId, reason))
        end()
    }

    private fun end() {
        Bench.mark("ended")
        preListen
            ?.drop
            ?.cancel(false) // a TalkStart that failed before taking the pre-listen over: stopMic below closes it
        preListen = null
        audio.releaseFocus()
        audio.stopMic()
        audio.stopPlayback()
        sttNow?.let(::closeLater)
        ttsNow?.let(::closeLater)
        if (talk?.callId != null) onCall(null)
        talk = null
        reset()
    }

    private fun closeLater(provider: Provider) = io.execute {
        try {
            provider.close()
        } catch (e: Throwable) {
            log("closing a voice provider failed: ${e::class.simpleName}", null)
        }
    }

    private fun entries(kind: String) = talk!!.let { if (kind == "stt") it.stt else it.tts }

    /**
     * The first usable entry from `first` on; a connection runs on `io` and comes back here. `ask` (at TalkStart): a
     * token missing or within TOKEN_MARGIN_SECONDS of expiry is asked for and the entry started on the answer (D-CX);
     * `answered`: that answer came for `first`. STT with none left ends the conversation; TTS with none left speaks
     * nothing (its spans stay unheard and count as reports).
     */
    private fun start(kind: String, first: Int, ask: Boolean = false, answered: Boolean = false) {
        val current = talk ?: return
        val entries = entries(kind)
        for (i in first until entries.size) {
            val entry = entries[i]
            if (entry.provider == "local") return use(kind, i, null)
            val asking = ask && !(answered && i == first)
            val t = token(kind, i, if (asking) TOKEN_MARGIN_SECONDS * 1000L else 0L)
            val tokenless = entry.provider == "system" // Android's own speech needs no token
            if (
                t == null &&
                    asking &&
                    !tokenless &&
                    ask(kind, i) { if (talk === current) start(kind, i, ask = true, answered = true) }
            )
                return
            if (t == null && !tokenless) {
                problem(kind, i, "voice.$kind entry ${i + 1} (${entry.provider}): no token")
                continue
            }
            val provider: Provider =
                (if (kind == "stt") sttClient(entry) else tts[entry.provider]?.invoke(entry)) ?: continue
            if (provider.singleUse) drop(kind, i) // spent by this connection whatever comes of it
            io.execute {
                val error =
                    try {
                        provider.start(t)
                        null
                    } catch (e: Throwable) {
                        // any failure to connect skips the entry, a missing native library too
                        e
                    }
                post {
                    when {
                        talk !== current -> closeLater(provider) // ended while connecting
                        error == null -> use(kind, i, provider)
                        else -> {
                            refused(kind, i, entry, error)
                            closeLater(provider)
                            start(kind, i + 1)
                        }
                    }
                }
            }
            return
        }
        if (kind == "stt") {
            problem(kind, null, "no voice.stt entry is usable; the conversation ends")
            ended("error")
        } else {
            problem(kind, null, "no voice.tts entry is usable; Clark's answers stay in the chat")
            ttsReady = true
            speakWaiting()
        }
    }

    /** An STT client whose events count only while it is the one in use (a failed one may still send some). */
    private fun sttClient(entry: ProviderEntry): Stt? {
        var box: Stt? = null
        val events =
            SttEvents(
                partial = { text -> post { if (box != null && box === sttNow) partial(text) } },
                final = { text -> post { if (box != null && box === sttNow) final(text) } },
                failed = { e -> post { box?.let { failed("stt", it, e) } } },
            )
        box = stt[entry.provider]?.invoke(entry, events)
        return box
    }

    private fun use(kind: String, i: Int, provider: Provider?) {
        if (kind == "stt") {
            sttNow = provider as Stt?
            sttAt = i
            localStt = provider == null
            Bench.mark("stt_ready", entries(kind)[i].provider)
            utterance?.forEach(::upstream) // what the owner said since the onset, to the provider taking over
            if (localStt) utterance = null
        } else {
            if (i != ttsAt)
                send(TtsUsing(talk!!.conversationId, i)) // `voice` sends say or say_local by the entry in use
            ttsNow = provider as Tts?
            ttsAt = i
            ttsReady = true
        }
        // it works: the runs of failures of this entry, and of the kind as a whole, are over
        val cleared = listOf(problems.remove(kind to i), problems.remove(kind to null)).any { it != null }
        if (cleared) log("voice.$kind: using entry ${i + 1} (${entries(kind)[i].provider})", null)
        if (kind == "tts") speakWaiting()
    }

    /** Logged once per run of the same failure of entry `i` (null: of the kind as a whole); true when new. */
    private fun problem(kind: String, i: Int?, problem: String): Boolean {
        if (problems[kind to i] == problem) return false
        log(problem, null)
        problems[kind to i] = problem
        return true
    }

    private fun refused(kind: String, i: Int, entry: ProviderEntry, e: Throwable) {
        // never an SDK's text: it may quote a token
        val why = (if (e is ProviderError) e.message else e::class.simpleName) ?: "failed"
        if (problem(kind, i, "voice.$kind entry ${i + 1} (${entry.provider}) failed: $why")) {
            send(ProviderFailed(kind, i, why)) // `voice` tells Core (D-I4)
        }
        if (e is ProviderError && e.refused) drop(kind, i)
    }

    /** A spent or refused token: forgotten, and a new one asked for. */
    private fun drop(kind: String, i: Int) {
        val held = tokens.getValue(kind)
        if (i < held.size) held[i] = null
        want(kind, i)
    }

    /**
     * A provider in use failed: the next entry takes over (never the same one again). Every other sentence it was
     * saying with nothing of it played yet is the next entry's to say (D-I1): whatever the closed provider still
     * reports of it no longer counts. One partly played is complete with that part, whether or not the closed provider
     * ever ends it. `again`: it only closed for idleness, so its own entry is opened again, on a new token.
     */
    private fun failed(kind: String, provider: Provider, e: ProviderError, again: Boolean = false) {
        val current = if (kind == "stt") sttNow else ttsNow
        if (current !== provider || talk == null) return // already replaced
        val at = if (kind == "stt") sttAt else ttsAt
        if (!again) refused(kind, at, entries(kind)[at], e)
        if (kind == "stt") sttNow = null
        else {
            ttsNow = null
            ttsReady = false
            for (s in sentences.values) if (s.speaking === provider) {
                s.speaking = null
                if (
                    s.fedBytes > 0
                ) { // a part played: it stays a part, as `spoken` makes it; the closed provider may never end it
                    s.failed = true
                    s.complete = true
                } else {
                    s.pieces.clear()
                    s.fed = 0
                    s.tts = null
                }
            }
        }
        closeLater(provider)
        start(kind, if (again) at else at + 1, ask = again)
        pump()
    }

    // --- the microphone and STT

    private fun upstream(pcm: ByteArray) {
        if (localStt) {
            sendFrame(BinaryFrame.pack(BinaryFrame.MIC, micSeq and 0xFFFFFFFFL, pcm))
            micSeq++
        } else {
            sttNow?.feed(pcm)
        }
    }

    private fun micFrame(heard: ByteArray) {
        val pcm = if (muted) ByteArray(heard.size) else heard // muted: silence, so STT and the VAD hear nothing
        if (!speaking) onLevel(level(pcm))
        upstream(pcm)
        if (audio.speech(pcm)) {
            lastSpeech = clock()
            silenceMs = 0
            if (!ownerSpeaking) { // onset
                ownerSpeaking = true
                word = false
                send(SpeechStarted(talk!!.conversationId))
                if (utterance == null && !localStt) utterance = ArrayDeque(pre)
                if (sentences.isNotEmpty() && audio.earphones()) pause()
            }
        } else if (ownerSpeaking) {
            silenceMs += pcm.size / BYTES_PER_MS
            if (silenceMs >= LOCAL_PAUSE_MS) {
                ownerSpeaking = false
                send(SpeechEnded(talk!!.conversationId))
                if (localStt) speechEnd = lastSpeech // `voice` decides the end of the turn; the device's best clock
                if (paused && !word) { // a cough: Clark goes on from the sentence start
                    paused = false
                    pump()
                }
            }
        }
        val kept = utterance ?: pre
        kept.addLast(pcm)
        // a sound with no words (a cough) never gets the final text that ends an utterance: bounded too
        if (kept.size > (if (kept === pre) PRE_SPEECH_MS else UTTERANCE_KEEP_MS) / FRAME_MS) kept.removeFirst()
    }

    private fun partial(text: String) {
        if (!hasWord(text)) return
        word = true
        if (sentences.isNotEmpty()) {
            send(CutIn(talk!!.conversationId))
            stopPlayback()
        }
    }

    private fun final(text: String) {
        utterance = null
        pre.clear()
        if (hasWord(text)) {
            speechEnd = lastSpeech
            send(
                Utterance(
                    talk!!.conversationId,
                    text,
                    sttNow!!.name,
                    mapOf("final" to (clock() - lastSpeech).toInt()),
                )
            )
        }
    }

    // --- TTS and playback

    /** Every cloud sentence waiting for a provider. */
    private fun speakWaiting() {
        for ((seq, s) in sentences.entries.toList()) if (!s.local && !s.complete && s.speaking == null) speak(seq)
    }

    private fun speak(seq: Int) {
        val s = sentences[seq] ?: return
        if (!ttsReady) return // a provider is connecting: `use` comes back here
        val provider = ttsNow
        if (provider == null) { // no entry left, or `local`, whose sound only `voice` makes: dropped, never said
            sentences.remove(seq)
            send(Heard(s.messageId, seq, s.heard, null, s.tts, settled = true))
            return pump()
        }
        s.speaking = provider
        provider.say(
            seq,
            s.text,
            { chunk -> post { if (sentences[seq] === s && s.speaking === provider) heardChunk(s, chunk, provider) } },
            { e -> post { if (sentences[seq] === s && s.speaking === provider) spoken(seq, s, provider, e) } },
        )
    }

    private fun heardChunk(s: Sentence, chunk: Chunk, provider: Tts) {
        s.tts = provider.name
        s.pieces += chunk
        pump()
    }

    private fun spoken(seq: Int, s: Sentence, provider: Tts, e: ProviderError?) {
        s.speaking = null
        if (e == null || s.fedBytes > 0) {
            // A part played before a failure stays a part, never done; marked before the fallback, which may settle
            // every waiting sentence at once (no entry left, or local next) and must not take this one as waiting.
            s.failed = e != null
            s.complete = true
        }
        if (e != null) {
            val again = e.idle && !s.reopened
            if (again) s.reopened = true
            failed("tts", provider, e, again)
        }
        if (!s.complete) { // nothing of it was played: the next entry says all of it
            s.pieces.clear()
            s.fed = 0
            return speak(seq)
        }
        pump()
    }

    /** Hands the player every sentence's new audio in order, up to the first one still arriving. */
    private fun pump() {
        if (paused) return
        for ((seq, s) in sentences) {
            if (s.fed < s.pieces.size || (s.complete && !s.played)) {
                val new = s.pieces.subList(s.fed, s.pieces.size)
                val pcm =
                    ByteArray(new.sumOf { it.pcm.size }).also { out ->
                        var at = 0
                        for (piece in new) {
                            piece.pcm.copyInto(out, at)
                            at += piece.pcm.size
                        }
                    }
                audio.play(seq, s.rate, pcm, new.flatMap { it.timings }, s.local)
                s.fed = s.pieces.size
                s.fedBytes += pcm.size
                s.played = true
            }
            if (s.complete && !s.completed) {
                audio.complete(seq)
                s.completed = true
            }
            if (!s.complete) break
        }
    }

    private fun pause() {
        audio.clear()
        paused = true
        speaking = false
        for (s in sentences.values) { // resumed from each sentence's start
            s.fed = 0
            s.fedBytes = 0
            s.played = false
            s.completed = false
        }
    }

    private fun stopPlayback() {
        audio.clear()
        sentences.clear()
        paused = false
        speaking = false
        ttsNow?.cancel()
    }

    /**
     * The player's report: characters heard (sent when they grow, or with the first sound after an utterance), and a
     * sentence played to its end is whole (`chars` null), unless a failure cut it short (then the characters heard, so
     * `voice` keeps the rest unheard); that last report is `settled`, as is the one for a sentence dropped unsaid.
     */
    private fun played(position: Position) {
        val s = sentences[position.seq] ?: return
        if (talk == null) return
        // A sentence that ended is followed at once by the next one the player holds.
        speaking = !paused && (!position.done || sentences.any { (seq, next) -> seq > position.seq && next.played })
        if (!position.done || position.chars > 0) line = s.text.ifEmpty { line }
        val first = speechEnd?.let { (clock() - it).toInt() }
        speechEnd = null
        if (first != null) Bench.mark("first_sound", s.tts.orEmpty())
        if (position.done) {
            sentences.remove(position.seq)
            if (sentences.isEmpty()) Bench.mark("quiet")
            val chars = if (s.failed) maxOf(s.heard, position.chars) else null
            send(Heard(s.messageId, position.seq, chars, first, s.tts, settled = true))
            return
        }
        if (position.chars > s.heard || first != null) {
            s.heard = maxOf(s.heard, position.chars)
            send(Heard(s.messageId, position.seq, s.heard, first, s.tts))
        }
    }
}
