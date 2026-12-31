package com.aston4215.clark.voice

import com.aston4215.clark.About
import com.aston4215.clark.BinaryFrame
import com.aston4215.clark.CutIn
import com.aston4215.clark.EntryToken
import com.aston4215.clark.FRAME_MS
import com.aston4215.clark.Heard
import com.aston4215.clark.LOCAL_PAUSE_MS
import com.aston4215.clark.PRE_LISTEN_MS
import com.aston4215.clark.Positions
import com.aston4215.clark.ProviderEntry
import com.aston4215.clark.ProviderFailed
import com.aston4215.clark.Say
import com.aston4215.clark.SayLocal
import com.aston4215.clark.SpeechEnded
import com.aston4215.clark.SpeechStarted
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
import java.io.File
import java.time.Instant
import java.util.concurrent.Executors
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val FRAME = 640 // 20 ms of 16 kHz s16le
private val SILENCE = ByteArray(FRAME)
private val LOUD = ByteArray(FRAME) { if (it % 2 == 1) 0x10 else 0 }
private const val CONV = "conv-1"
private const val MSG = "msg-1"

private fun token(name: String, seconds: Long = 600, region: String = "koreacentral") =
    EntryToken(name, Instant.now().plusSeconds(seconds).toString(), region)

private val STT0 = Positions(listOf(0), emptyList()) // what an answer answers
private val TTS0 = Positions(emptyList(), listOf(0))

private fun loud(frames: Int) = ByteArray(FRAME * frames).also { for (i in 1 until it.size step 2) it[i] = 0x10 }

/** The phone's audio: the microphone, VAD (speech = any sample not zero) and the player, recorded. */
private class FakeAudio : Audio {
    var onFrame: ((ByteArray) -> Unit)? = null
    var micOn = false
    var earphones = false
    val played = mutableListOf<Triple<Int, Int, Int>>() // seq, rate, bytes; emptied by clear
    var clears = 0
    val completes = mutableListOf<Int>()
    var micFails = false
    var micStarts = 0

    override fun startMic(onFrame: (ByteArray) -> Unit, onLost: () -> Unit) {
        micStarts++
        if (micFails) throw SecurityException("the microphone type was refused")
        this.onFrame = onFrame
        micOn = true
    }

    override fun stopMic() {
        micOn = false
    }

    override fun resetVad() {}

    override fun speech(pcm: ByteArray) = pcm.any { it != 0.toByte() }

    override fun play(seq: Int, rate: Int, pcm: ByteArray, timings: List<Pair<Int, Int>>, local: Boolean) {
        played += Triple(seq, rate, pcm.size)
    }

    override fun complete(seq: Int) {
        completes += seq
    }

    override fun clear() {
        clears++
        played.clear()
    }

    override fun stopPlayback() = clear()

    override fun earphones() = earphones

    var focus = 0 // held now (0 or 1)
    var focusRequests = 0

    override fun holdFocus() {
        focus = 1
        focusRequests++
    }

    override fun releaseFocus() {
        focus = 0
    }
}

private class FakeStt(entry: ProviderEntry, val events: SttEvents, val error: Throwable? = null) : Stt {
    override val name = entry.provider
    override val singleUse = entry.provider == "elevenlabs"
    var token: String? = null
    override var region: String? = null
    val fed = mutableListOf<ByteArray>()
    var closed = false

    override fun start(token: EntryToken?) {
        error?.let { throw it }
        this.token = token?.token
        region = token?.region
    }

    override fun feed(pcm: ByteArray) {
        fed += pcm
    }

    override fun renew(token: EntryToken) {
        if (!singleUse) this.token = token.token
    }

    override fun close() {
        closed = true
    }
}

/**
 * 0.5 s of audio a sentence, the first 3 characters heard at 200 ms and all 6 at 500 ms; or failing. `hold`: every
 * sentence waits, its audio and end kept in `chunks` and `ends` for the test to call.
 */
private class FakeTts(
    entry: ProviderEntry,
    val fail: ProviderError?,
    val failAfter: Boolean,
    val hold: Boolean = false,
    val asleep: () -> Boolean = { false },
) : Tts {
    override val name = entry.provider
    override val singleUse = entry.provider == "elevenlabs"
    var token: String? = null
    override var region: String? = null
    val said = mutableListOf<Pair<Int, String>>()
    val chunks = mutableListOf<(Chunk) -> Unit>()
    val ends = mutableListOf<(ProviderError?) -> Unit>()

    override fun start(token: EntryToken?) {
        this.token = token?.token
        region = token?.region
    }

    override fun say(seq: Int, text: String, onChunk: (Chunk) -> Unit, onEnd: (ProviderError?) -> Unit) {
        if (asleep()) return onEnd(ProviderError("closed", idle = true))
        said += seq to text
        if (hold) return chunks.add(onChunk).let { ends.add(onEnd) }.let {}
        if (fail != null && !failAfter) return onEnd(fail)
        if (text.isEmpty()) return onEnd(null) // nothing to say: no audio
        if (failAfter) {
            onChunk(Chunk(loud(10), listOf(200 to 3)))
            return onEnd(fail)
        }
        onChunk(Chunk(loud(25), listOf(200 to 3, 500 to 6)))
        onEnd(null)
    }

    override fun cancel() {}

    override fun renew(token: EntryToken) {
        if (!singleUse) this.token = token.token
    }

    override fun close() {}
}

class PhoneVoiceTest {
    private val sent = mutableListOf<Any>()
    private val errors = mutableListOf<String>()
    private val audio = FakeAudio()
    private val stts = mutableListOf<FakeStt>()
    private val ttss = mutableListOf<FakeTts>()
    private val ttsFail = mutableMapOf<String, Pair<ProviderError, Boolean>>() // provider -> (error, after some audio)
    private var asleep = 0 // so many of the next `say` calls find the socket closed by the provider's idle limit
    private val ttsHold = mutableSetOf<String>() // providers whose sentences wait for the test
    private var now = System.currentTimeMillis() // the wall clock token expiry is read against
    private val loop = Executors.newSingleThreadScheduledExecutor()
    private val sttError = mutableMapOf<String, Throwable>() // provider -> what its start throws
    private var offline = false // the link is down: nothing is queued
    private val sttFactory: (ProviderEntry, SttEvents) -> Stt = { e, ev ->
        FakeStt(e, ev, sttError[e.provider]).also { stts += it }
    }
    private val ttsFactory: (ProviderEntry) -> Tts = { e ->
        ttsFail[e.provider]
            .let { FakeTts(e, it?.first, it?.second == true, e.provider in ttsHold) { asleep-- > 0 } }
            .also { ttss += it }
    }
    private val shown = mutableListOf<Talking?>() // what the talk screens were told
    private val levels = mutableListOf<Float>()
    private var noLink = 0
    private val calls = mutableListOf<String?>() // what the call service was told
    private val voice =
        PhoneVoice(
            send = { !offline && sent.add(it) },
            sendFrame = { sent += it },
            audio = audio,
            stt = mapOf("elevenlabs" to sttFactory, "azure" to sttFactory, "system" to sttFactory),
            tts = mapOf("elevenlabs" to ttsFactory, "azure" to ttsFactory, "system" to ttsFactory),
            log = { message, _ -> errors += message },
            loop = loop,
            io = { it.run() },
            wall = { now },
            onShow = { shown += it },
            onNoTalk = { noLink++ },
            onLevel = { levels += it },
            onCall = { calls += it },
        )

    @Test
    fun endWorksHereWhateverTheServerDoes() {
        start(stt = listOf("elevenlabs"))
        voice.hangUp()
        settle()
        assertTrue(sent.contains(TalkEnded(CONV, "owner")))
        assertEquals(null, shown.last())
    }

    /** Whether the call still rings here is the call service's to know (`callTalk`): it hears of every call's talk. */
    @Test
    fun everyCallsTalkIsToldToTheCallService() {
        voice.handle(TalkStart(CONV, entries("azure"), entries("local"), callId = "call-1"))
        settle()
        voice.handle(TalkEnd(CONV))
        settle()
        voice.handle(TalkStart(CONV, entries("azure"), entries("local")))
        settle()
        voice.handle(TalkEnd(CONV))
        settle()
        assertEquals(listOf("call-1", null), calls)
    }

    @Test
    fun muteFeedsSilenceAndTheScreensSeeIt() {
        start(stt = listOf("elevenlabs"))
        assertEquals(Talking(CONV, null, now, state = "listening", muted = false, line = null), shown.last())
        voice.mute(true)
        mic(LOUD)
        settle()
        assertTrue("muted: STT hears silence", stts[0].fed.last().all { it == 0.toByte() })
        assertEquals("and the VAD no onset", emptyList<SpeechStarted>(), of<SpeechStarted>())
        say(text = "the lights are on")
        voice.position(Position(0, 3, false))
        settle()
        assertEquals(true to "the lights are on", shown.last()!!.muted to shown.last()!!.line)
        voice.handle(TalkEnd(CONV))
        settle()
        assertEquals(null, shown.last())
    }

    @Test
    fun focusHeldForConversation() {
        voice.handle(TalkStart(CONV, entries("azure"), entries("local")))
        settle()
        assertEquals(1, audio.focus) // held while the conversation runs
        audio.onFrame!!(LOUD)
        audio.onFrame!!(SILENCE)
        settle()
        assertEquals(1, audio.focus)
        voice.handle(TalkEnd(CONV))
        settle()
        assertEquals(0, audio.focus)
        assertEquals(1, audio.focusRequests)
    }

    /** Frame `i` of a pre-listen: loud, its first byte says which. */
    private fun marked(i: Int) = LOUD.copyOf().also { it[0] = (i % 100 + 1).toByte() }

    @Test
    fun keptFramesReachSttAfterTalkStart() {
        voice.talkKey()
        settle()
        assertTrue(audio.micOn)
        for (i in 0 until 3) mic(marked(i))
        settle()
        assertEquals("nothing is sent before TalkStart but the request", listOf<Any>(TalkWanted()), sent)
        start()
        assertEquals("one microphone, taken over", 1, audio.micStarts)
        mic(marked(3))
        settle()
        assertEquals(
            "the kept frames in order, then the live one",
            listOf(1, 2, 3, 4),
            stts[0].fed.map { it[0].toInt() },
        )
    }

    @Test
    fun preListenDropsAfterTimeout() {
        voice.talkKey()
        settle()
        mic(marked(0))
        settle()
        Thread.sleep(PRE_LISTEN_MS + 300L)
        settle()
        assertFalse(audio.micOn)
        start()
        assertEquals("a conversation after the drop opens its own microphone", 2, audio.micStarts)
        assertEquals(0, stts[0].fed.size)
    }

    @Test
    fun sideKeyWhileTalkOpenDoesNotPreListen() {
        start()
        voice.talkKey()
        settle()
        assertEquals(1, audio.micStarts)
        assertEquals(listOf(TalkWanted()), of<TalkWanted>())
    }

    @Test
    fun secondKeyKeepsOneBuffer() {
        voice.talkKey()
        settle()
        mic(marked(0))
        voice.talkKey()
        settle()
        mic(marked(1))
        settle()
        assertEquals(1, audio.micStarts)
        assertEquals(2, of<TalkWanted>().size)
        start()
        assertEquals(listOf(1, 2), stts[0].fed.map { it[0].toInt() })
    }

    @Test
    fun linkDownDoesNotPreListen() {
        offline = true
        voice.talkKey()
        settle()
        assertEquals(0, audio.micStarts)
        assertFalse(audio.micOn)
        assertEquals("the owner is told", 1, noLink)
    }

    @Test
    fun aTalkFromAnAlarmSaysWhatItIsAbout() {
        voice.talkKey(About("critical", "e1"))
        settle()
        assertEquals(listOf(TalkWanted(About("critical", "e1"))), of<TalkWanted>())
    }

    @Test
    fun keptAudioCappedAtPreListenMs() {
        voice.talkKey()
        settle()
        for (i in 0 until PRE_LISTEN_MS / FRAME_MS + 50) mic(marked(i))
        settle()
        start()
        assertEquals(PRE_LISTEN_MS / FRAME_MS, stts[0].fed.size)
    }

    @Test
    fun aMovedTalkIsShownAndEndedFromHere() {
        voice.talkKey()
        settle()
        assertTrue(audio.micOn)
        voice.handle(TalkMoved(conversationId = CONV, deviceName = "Phone", callId = null))
        settle()
        assertEquals("Phone", shown.last()?.movedTo)
        assertFalse(audio.micOn) // the other device hears now
        voice.hangUp()
        settle()
        assertEquals(TalkEnded(CONV, "owner"), sent.last())
        assertNull(shown.last())
    }

    @Test
    fun aMovedTalkThatComesBackOpensHere() {
        voice.handle(TalkMoved(CONV, "Phone", null))
        settle()
        assertEquals("Phone", shown.last()?.movedTo)
        start()
        assertNull(shown.last()!!.movedTo)
        assertTrue(audio.micOn)
    }

    @Test
    fun aMovedTalkEndsWithItsOwnEndOrTheLink() {
        voice.handle(TalkMoved(CONV, "Phone", null))
        voice.handle(TalkEnd("another"))
        settle()
        assertEquals("another talk's end is not this one's", "Phone", shown.last()?.movedTo)
        voice.handle(TalkEnd(CONV))
        settle()
        assertNull(shown.last())
        voice.handle(TalkMoved(CONV, "Phone", null))
        settle()
        assertEquals("Phone", shown.last()?.movedTo)
        voice.linkLost() // it may end while the link is down, and no TalkEnd would say so
        settle()
        assertNull(shown.last())
        assertEquals(emptyList<TalkEnded>(), of<TalkEnded>())
    }

    @Test
    fun askingAgainWhileTheTalkIsElsewhereOpensNoMicrophone() {
        voice.handle(TalkMoved(CONV, "Phone", null))
        voice.talkKey(About("critical", "e1"))
        settle()
        assertEquals("Core still hears what it is about", listOf(TalkWanted(About("critical", "e1"))), of<TalkWanted>())
        assertEquals(0, audio.micStarts)
        assertEquals("Phone", shown.last()?.movedTo)
    }

    @Test
    fun anEndBeforeTheTalkCameEndsItWhereverItOpens() {
        voice.talkKey()
        settle()
        voice.hangUp()
        voice.handle(TalkMoved(CONV, "Phone", null))
        settle()
        assertEquals(listOf(TalkEnded(CONV, "owner")), of<TalkEnded>())
        assertNull(shown.lastOrNull())
        start() // it came back here before the End was read
        assertEquals(2, of<TalkEnded>().size)
        assertFalse(audio.micOn)
        assertEquals("never opened again", 1, audio.micStarts)
        voice.talkKey()
        settle()
        start()
        assertEquals("asked for again: it opens", CONV, shown.last()?.conversationId)
    }

    @Test
    fun anEndWithNothingAskedForRefusesNothing() {
        voice.hangUp() // a second tap on End
        start() // the watch's talk, heard here
        assertEquals(CONV, shown.last()?.conversationId)
        voice.handle(TalkEnd(CONV))
        voice.talkKey()
        settle()
        voice.hangUp()
        voice.handle(TalkStart(CONV, entries("azure"), entries("local"), callId = "call-1"))
        settle()
        assertEquals("an answered call is another matter", "call-1", shown.last()?.callId)
    }

    @Test
    fun hangUpBeforeTheTalkClosesTheMicrophone() {
        voice.talkKey()
        settle()
        assertTrue(audio.micOn)
        voice.hangUp()
        settle()
        assertFalse(audio.micOn)
    }

    @After fun stop() = loop.shutdownNow().let {}

    /** Everything posted so far (and what that posted) has run. */
    private fun settle() = repeat(5) { loop.submit {}.get() }

    private fun entries(vararg providers: String) = providers.map { ProviderEntry(it) }

    private fun start(
        stt: List<String> = listOf("elevenlabs", "azure"),
        tts: List<String> = listOf("elevenlabs"),
        sttTokens: List<EntryToken?>? = null,
    ) {
        voice.handle(
            Tokens(
                sttTokens ?: stt.map { if (it == "local" || it == "system") null else token("stt-$it") },
                tts.map { if (it == "local" || it == "system") null else token("tts-$it") },
            )
        )
        voice.handle(TalkStart(CONV, entries(*stt.toTypedArray()), entries(*tts.toTypedArray())))
        settle()
    }

    private fun say(seq: Int = 0, text: String = "불 좀 켜 줘") {
        voice.handle(Say(seq, MSG, text))
        settle()
    }

    private fun mic(pcm: ByteArray) = audio.onFrame!!(pcm)

    private inline fun <reified T> of() = sent.filterIsInstance<T>()

    @Test
    fun talkStartOpensFirstProvider() {
        // the first STT entry has no token (no key stored): skipped for the next at once
        start(
            stt = listOf("elevenlabs", "azure"),
            tts = listOf("azure", "elevenlabs"),
            sttTokens = listOf(null, token("stt-azure")),
        )
        assertTrue(audio.micOn)
        assertEquals(emptyList<FakeStt>(), stts)
        assertEquals(
            "asked at the talk's start (D-CX)",
            listOf(TokensWanted(listOf(0), emptyList())),
            of<TokensWanted>(),
        )
        voice.handle(Tokens(listOf(null, null), listOf(null, null), STT0)) // none came (no key stored): the next entry
        settle()
        assertEquals(listOf("azure" to "stt-azure"), stts.map { it.name to it.token })
        assertEquals(listOf("azure" to "tts-azure"), ttss.map { it.name to it.token })
        assertEquals("an Azure token is not single-use", 1, of<TokensWanted>().size)

        voice.handle(TalkEnd(CONV))
        settle()
        assertFalse(audio.micOn)
        assertTrue(stts[0].closed)
        assertEquals(emptyList<String>(), errors.filter { it.startsWith("voice task") })
    }

    @Test
    fun systemEntryStartsWithoutToken() {
        // Android's own speech needs no token: started at once, nothing asked for, no problem reported
        start(stt = listOf("system"), tts = listOf("system"))
        assertEquals(listOf<Pair<String, String?>>("system" to null), stts.map { it.name to it.token })
        assertEquals(listOf<Pair<String, String?>>("system" to null), ttss.map { it.name to it.token })
        assertEquals(emptyList<TokensWanted>(), of<TokensWanted>())
        assertEquals(emptyList<ProviderFailed>(), of<ProviderFailed>())
        assertEquals(emptyList<String>(), errors)
    }

    @Test
    fun sttFallbackReplaysUtterance() {
        start(stt = listOf("elevenlabs", "azure"))
        val first = stts[0]
        val speech =
            File(System.getProperty("clark.speech")!!).readBytes().let { pcm ->
                (0 until pcm.size / FRAME).map { pcm.copyOfRange(it * FRAME, (it + 1) * FRAME) }
            }
        speech.take(60).forEach(::mic) // 0.5 s of silence, then 0.7 s of the words
        settle()
        val onset = speech.indexOfFirst { f -> f.any { it != 0.toByte() } }
        first.events.failed(ProviderError("quota_exceeded", refused = true))
        settle()
        val second = stts[1]
        assertEquals("azure" to "stt-azure", second.name to second.token)
        speech.drop(60).forEach(::mic)
        settle()
        // the utterance since its onset, then everything after the failure: nothing the owner said is lost
        val fed = second.fed.flatMap { it.asList() }
        val said = speech.drop(onset).flatMap { it.asList() }
        assertTrue(java.util.Collections.indexOfSubList(fed, said) >= 0)
        assertTrue(TokensWanted(listOf(0), emptyList()) in sent)
        second.events.final("불 좀 켜 줘.")
        first.events.final("불 좀") // a late event of the failed provider is not the owner's words
        settle()
        val utterances = of<Utterance>()
        assertEquals(listOf(Pair("불 좀 켜 줘.", "azure")), utterances.map { Pair(it.text, it.provider) })
        assertTrue("final" in utterances[0].marks)
    }

    @Test
    fun earphoneOnsetPausesAndResumes() {
        audio.earphones = true
        start()
        say()
        assertEquals(listOf(0 to 16_000), audio.played.map { it.first to it.second })
        mic(LOUD) // a cough
        settle()
        assertEquals(1, audio.clears)
        assertEquals(emptyList<Triple<Int, Int, Int>>(), audio.played)
        repeat(LOCAL_PAUSE_MS / 20) { mic(SILENCE) }
        settle()
        // no word came: the sentence plays again from its start
        assertEquals(listOf(Triple(0, 16_000, FRAME * 25)), audio.played)
        assertEquals(emptyList<CutIn>(), of<CutIn>())
    }

    @Test
    fun onsetAndEndOfSpeechGoToVoice() {
        // every onset, with Clark quiet too, and its end after LOCAL_PAUSE_MS of silence: `voice` stops its silence
        // clock while the owner speaks (cloud STT gives it no other sign)
        start()
        mic(LOUD)
        mic(LOUD)
        settle()
        assertEquals(listOf(SpeechStarted(CONV)), of<SpeechStarted>())
        assertEquals(emptyList<SpeechEnded>(), of<SpeechEnded>())
        repeat(LOCAL_PAUSE_MS / 20) { mic(SILENCE) }
        settle()
        assertEquals(listOf(SpeechEnded(CONV)), of<SpeechEnded>())
    }

    @Test
    fun wordWhileSpeakingCutsIn() {
        start()
        say()
        val stt = stts[0]
        stt.events.partial("...") // no word: echo or noise cuts nothing
        settle()
        assertEquals(emptyList<CutIn>(), of<CutIn>())
        stt.events.partial("잠깐")
        settle()
        assertEquals(listOf(CutIn(CONV)), of<CutIn>())
        assertEquals(1, audio.clears)
        stt.events.partial("잠깐만") // once per cut
        settle()
        assertEquals(1, of<CutIn>().size)
    }

    @Test
    fun noSameEntryRetry() {
        // a failing entry is not tried again, even for a failure worth it: the next entry starts
        start(stt = listOf("azure", "elevenlabs"))
        stts[0].events.failed(ProviderError("canceled ServiceTimeout"))
        settle()
        assertEquals(listOf("azure", "elevenlabs"), stts.map { it.name })
        assertEquals(emptyList<TalkEnded>(), of<TalkEnded>())
        stts[1].events.failed(ProviderError("rate_limited")) // no entry left
        settle()
        assertEquals(listOf(TalkEnded(CONV, "error")), of<TalkEnded>())
        assertFalse(audio.micOn)
    }

    @Test
    fun providerFailureSentOnce() {
        // a new problem goes to `voice` (which tells Core); the same one again in the run sends nothing (D-R, D-I4)
        sttError["azure"] = ProviderError("quota_exceeded")
        start(stt = listOf("azure", "elevenlabs"))
        assertEquals(listOf(ProviderFailed("stt", 0, "quota_exceeded")), of<ProviderFailed>())
        voice.handle(TalkEnd(CONV))
        start(stt = listOf("azure", "elevenlabs")) // the next conversation: the same failure, the same run
        assertEquals(4, stts.size)
        assertEquals(1, of<ProviderFailed>().size)
    }

    @Test
    fun staleTokenAskedAtTalkStart() {
        // a token within TOKEN_MARGIN_SECONDS of expiry at TalkStart is asked for; STT starts on the answer, and the
        // words spoken meanwhile reach it (D-CX)
        voice.handle(Tokens(listOf(token("old", seconds = 30)), listOf(null)))
        voice.handle(TalkStart(CONV, entries("azure"), entries("local")))
        settle()
        assertEquals(listOf(TokensWanted(listOf(0), emptyList())), of<TokensWanted>())
        assertEquals(emptyList<FakeStt>(), stts)
        val speech =
            File(System.getProperty("clark.speech")!!).readBytes().let { pcm ->
                (0 until pcm.size / FRAME).map { pcm.copyOfRange(it * FRAME, (it + 1) * FRAME) }
            }
        speech.take(60).forEach(::mic)
        val onset = speech.indexOfFirst { f -> f.any { it != 0.toByte() } }
        voice.handle(Tokens(listOf(token("new")), listOf(null), STT0))
        settle()
        assertEquals(listOf("new"), stts.map { it.token })
        val fed = stts[0].fed.flatMap { it.asList() }
        assertTrue(java.util.Collections.indexOfSubList(fed, speech.subList(onset, 60).flatMap { it.asList() }) >= 0)
        assertEquals(emptyList<TalkEnded>(), of<TalkEnded>())
    }

    @Test
    fun answersInAnyOrderMatchExactly() {
        // STT and TTS asked at once at TalkStart; the TTS entry's null answer (no key stored) comes back first. It
        // answers only the TTS position: the conversation goes on, STT starts on its own answer, and held tokens stay.
        voice.handle(Tokens(listOf(token("old", seconds = 30), token("s1")), listOf(null)))
        voice.handle(TalkStart(CONV, entries("azure", "azure"), entries("elevenlabs")))
        settle()
        assertEquals(
            setOf(TokensWanted(listOf(0), emptyList()), TokensWanted(emptyList(), listOf(0))),
            of<TokensWanted>().toSet(),
        )
        voice.handle(Tokens(listOf(null, null), listOf(null), TTS0))
        settle()
        assertEquals("STT still waits for its own answer", emptyList<FakeStt>(), stts)
        assertEquals(emptyList<TalkEnded>(), of<TalkEnded>())
        voice.handle(Tokens(listOf(token("new"), null), listOf(null), STT0))
        settle()
        assertEquals(listOf("azure" to "new"), stts.map { it.name to it.token })
        assertEquals(emptyList<TalkEnded>(), of<TalkEnded>())
        // the held second token survived both answers: an STT failure falls to it
        stts[0].events.failed(ProviderError("rate_limited"))
        settle()
        assertEquals(listOf("new", "s1"), stts.map { it.token })
    }

    @Test
    fun refreshCatchesUpOnMessage() {
        // a scheduled refresh does not run in deep sleep: any message after the refresh time asks at once
        voice.handle(Tokens(listOf(token("a", seconds = TOKEN_MARGIN_SECONDS + 10L)), emptyList()))
        settle()
        assertEquals(emptyList<TokensWanted>(), of<TokensWanted>())
        now += 20_000 // the phone slept past expires_at - TOKEN_MARGIN_SECONDS
        voice.handle(TalkEnd("another")) // whatever arrives at the wake
        settle()
        assertEquals(listOf(TokensWanted(listOf(0), emptyList())), of<TokensWanted>())
    }

    @Test
    fun azureTokenRenewedInPlace() {
        start(stt = listOf("azure"), tts = listOf("azure"))
        voice.handle(Tokens(listOf(token("stt-new")), listOf(token("tts-new"))))
        settle()
        assertEquals("stt-new" to "tts-new", stts[0].token to ttss[0].token)
    }

    @Test
    fun earphonePauseThenWord() {
        audio.earphones = true
        start()
        say()
        mic(LOUD) // paused
        settle()
        assertEquals(1, audio.clears)
        assertEquals(emptyList<Triple<Int, Int, Int>>(), audio.played)
        stts[0].events.partial("잠깐")
        settle()
        assertEquals(listOf(CutIn(CONV)), of<CutIn>())
        say(seq = 1, text = "네")
        assertEquals(listOf(1), audio.played.map { it.first })
    }

    @Test
    fun azureFailureEndsQueuedSentences() {
        // two sentences on one Azure TTS, the first fails: the second, queued on it, is said by the next entry, and
        // no settled Heard comes for it before that (D-I1)
        ttsHold += "azure"
        start(tts = listOf("azure", "elevenlabs"))
        say(0, "one")
        say(1, "two")
        val azure = ttss[0]
        azure.ends[0](ProviderError("canceled TooManyRequests"))
        azure.ends[1](null) // the old close: the queued sentence ended as if said
        settle()
        assertEquals(listOf(0 to "one", 1 to "two"), ttss[1].said)
        assertEquals(emptyList<Heard>(), of<Heard>().filter { it.seq == 1 })
        voice.position(Position(0, 6, done = true))
        voice.position(Position(1, 6, done = true))
        settle()
        assertEquals(
            listOf(Triple(0, null, "elevenlabs"), Triple(1, null, "elevenlabs")),
            of<Heard>().filter { it.settled }.map { Triple(it.seq, it.chars, it.tts) },
        )
    }

    @Test
    fun aPartlyPlayedSentenceCompletesWhenItsProviderFailsOnAnother() {
        // the second sentence's send fails while the first is partly played: the closed provider may never end the
        // first, so the failure completes it (the part that came), and the second goes to the next entry
        ttsHold += "elevenlabs"
        start(tts = listOf("elevenlabs", "azure"))
        say(0, "one")
        say(1, "two")
        val el = ttss[0]
        el.chunks[0](Chunk(loud(10), listOf(200 to 3)))
        settle()
        el.ends[1](ProviderError("closed"))
        settle()
        assertEquals(listOf(1 to "two"), ttss[1].said)
        assertEquals(listOf(0, 1), audio.completes)
        voice.position(Position(0, 3, done = true))
        settle()
        assertEquals(listOf(Triple(0, 3, true)), of<Heard>().map { Triple(it.seq, it.chars, it.settled) })
    }

    @Test
    fun aSentenceCutShortByAFailureIsNeverDone() {
        ttsFail["elevenlabs"] = ProviderError("quota_exceeded") to true
        start(tts = listOf("elevenlabs", "azure"))
        say()
        assertEquals(
            "its audio began: not said again",
            listOf(listOf(0 to "불 좀 켜 줘"), emptyList()),
            ttss.map { it.said },
        )
        voice.position(Position(0, 3, done = true)) // all of the part that came played
        settle()
        assertEquals(listOf(Pair(3, true)), of<Heard>().map { Pair(it.chars, it.settled) })
    }

    @Test
    fun ttsFallbackSaysTheSentenceAgainAndHeardIsDone() {
        ttsFail["elevenlabs"] = ProviderError("quota_exceeded") to false
        start(tts = listOf("elevenlabs", "azure"))
        mic(LOUD)
        settle()
        stts[0].events.final("불 켜") // the owner spoke: the first sound after it is measured
        say(text = "ok")
        assertEquals(listOf(listOf(0 to "ok"), listOf(0 to "ok")), ttss.map { it.said })
        assertEquals(listOf(Triple(0, 16_000, FRAME * 25)), audio.played)
        voice.position(Position(0, 3, done = false))
        voice.position(Position(0, 3, done = false)) // nothing new heard
        voice.position(Position(0, 6, done = true))
        settle()
        val heard = of<Heard>()
        assertEquals(listOf(Pair(0, 3), Pair(0, null)), heard.map { Pair(it.seq, it.chars) })
        assertEquals("the last one settles it", listOf(false, true), heard.map { it.settled })
        assertTrue(heard[0].firstSoundMs!! >= 0)
        assertEquals("the entry that played it", listOf("azure", "azure"), heard.map { it.tts })
        assertEquals(null, heard[1].firstSoundMs)
    }

    @Test
    fun aSocketClosedForIdlenessIsOpenedAgain() {
        // three quiet minutes end ElevenLabs' TTS socket: no failure, the same entry speaks on, on a new token
        start()
        voice.handle(
            Tokens(emptyList(), listOf(token("tts-fresh")), Positions(emptyList(), listOf(0)))
        ) // asked for as the first was spent
        asleep = 1
        say(text = "ok")
        assertEquals(
            listOf("tts-elevenlabs" to emptyList(), "tts-fresh" to listOf(0 to "ok")),
            ttss.map { it.token to it.said },
        )
        assertEquals(1, audio.played.size)
        assertEquals(emptyList<ProviderFailed>(), of<ProviderFailed>())
    }

    @Test
    fun anEntryThatClosesAgainAtOnceIsGivenUp() {
        start(tts = listOf("elevenlabs", "azure"))
        voice.handle(Tokens(emptyList(), listOf(token("tts-fresh")), Positions(emptyList(), listOf(0))))
        asleep = 2
        say(text = "ok")
        assertEquals(listOf("elevenlabs" to 0, "elevenlabs" to 0, "azure" to 1), ttss.map { it.name to it.said.size })
    }

    @Test
    fun aSoundNoWordsFollowDoesNotFillTheMemory() {
        // a cough gets no final text: a provider taking over gets the latest UTTERANCE_KEEP_MS, not all since then
        start(stt = listOf("azure", "elevenlabs"))
        mic(LOUD)
        repeat(UTTERANCE_KEEP_MS / 20 + 100) { mic(SILENCE) }
        settle()
        stts[0].events.failed(ProviderError("canceled ServiceTimeout"))
        settle()
        assertEquals(UTTERANCE_KEEP_MS / 20, stts[1].fed.size)
    }

    @Test
    fun ttsEntryInUseAndADroppedSentence() {
        // the device tells `voice` the TTS entry it speaks with; a sentence it cannot say (it fell back to `local`,
        // whose audio only `voice` makes) is dropped with a settled Heard, so `voice` never waits for it
        ttsFail["elevenlabs"] = ProviderError("quota_exceeded") to false
        start(tts = listOf("elevenlabs", "local"))
        assertEquals(listOf(TtsUsing(CONV, 0)), of<TtsUsing>())
        say()
        assertEquals(listOf(TtsUsing(CONV, 0), TtsUsing(CONV, 1)), of<TtsUsing>())
        assertEquals(listOf(Heard(MSG, 0, 0, null, null, settled = true)), of<Heard>())
        assertEquals(emptyList<Triple<Int, Int, Int>>(), audio.played)
    }

    @Test
    fun azureRefreshForAnotherRegionEndsTheStream() {
        start(stt = listOf("azure", "elevenlabs"), tts = listOf("azure", "elevenlabs"))
        voice.handle(Tokens(listOf(token("stt-same"), token("e")), listOf(token("tts-same"), token("e"))))
        settle()
        assertEquals(listOf("stt-same"), stts.take(1).map { it.token })
        assertEquals(listOf("tts-same"), ttss.take(1).map { it.token }) // same region: renewed in place, nothing ended
        assertEquals(1, stts.size)
        assertEquals(1, ttss.size)
        voice.handle(
            Tokens(
                listOf(token("stt-far", region = "eastus"), token("e")),
                listOf(token("tts-far", region = "eastus"), token("e")),
            )
        )
        settle()
        assertEquals("stt-same", stts[0].token) // never renewed: it ended
        assertEquals("tts-same", ttss[0].token)
        assertEquals(
            listOf("stt" to "region_changed", "tts" to "region_changed"),
            of<ProviderFailed>().map { it.kind to it.why },
        )
        assertEquals("elevenlabs", stts.last().name) // the next entry took over
    }

    @Test
    fun tokenAnswersChangeOnlyWhatTheyAnswer() {
        start(stt = listOf("azure"), tts = listOf("elevenlabs")) // the TTS token is spent at its connection: asked for
        assertEquals(listOf(TokensWanted(emptyList(), listOf(0))), of<TokensWanted>())
        voice.handle(Tokens(listOf(null), listOf(token("t0b")), TTS0)) // the answer: only its position changes
        voice.handle(TalkEnd(CONV))
        voice.handle(TalkStart(CONV, entries("azure"), entries("elevenlabs")))
        settle()
        assertEquals(listOf("stt-azure", "stt-azure"), stts.map { it.token })
        assertEquals(listOf("tts-elevenlabs", "t0b"), ttss.map { it.token })
    }

    @Test
    fun anErrorLoadingAProviderSkipsTheEntry() {
        sttError["azure"] = UnsatisfiedLinkError("no Speech SDK natives") // an Error, not an Exception
        start(stt = listOf("azure", "elevenlabs"))
        assertEquals(listOf("azure" to null, "elevenlabs" to "stt-elevenlabs"), stts.map { it.name to it.token })
        assertEquals(emptyList<TalkEnded>(), of<TalkEnded>())
    }

    @Test
    fun aPartlyPlayedSentenceKeepsItsHeardWhenNoEntryIsLeft() {
        ttsFail["elevenlabs"] = ProviderError("closed") to true
        start(tts = listOf("elevenlabs")) // no entry left
        say()
        voice.position(Position(0, 3, done = true)) // the part that came played
        settle()
        assertEquals(listOf(3), of<Heard>().map { it.chars })
        assertEquals(listOf(0), audio.completes)
    }

    @Test
    fun theNextSayLocalCompletesTheSentenceBefore() {
        start(stt = listOf("local"), tts = listOf("local"))
        voice.handle(SayLocal(1, MSG, "One.", 44_100))
        voice.audioFrame(BinaryFrame.pack(BinaryFrame.TTS, 1, ByteArray(1764)))
        settle()
        assertEquals(emptyList<Int>(), audio.completes)
        voice.handle(SayLocal(2, MSG, "Two.", 44_100))
        settle()
        assertEquals(listOf(1), audio.completes)
        assertEquals(listOf(Triple(1, 44_100, 1764)), audio.played)
        voice.position(Position(1, 0, done = true))
        settle()
        assertEquals(listOf("local"), of<Heard>().map { it.tts })
    }

    @Test
    fun anEmptySentenceIsCompleteAtOnce() {
        start()
        say(text = "")
        assertEquals(listOf(Triple(0, 16_000, 0)), audio.played)
        assertEquals(listOf(0), audio.completes)
    }

    @Test
    fun aMicrophoneThatDoesNotOpenEndsTheTalk() {
        audio.micFails = true
        start()
        assertEquals(listOf(TalkEnded(CONV, "mic")), of<TalkEnded>())
        assertEquals("no provider opened", emptyList<FakeStt>(), stts)
    }

    @Test
    fun nothingIsSentWhenTheLinkDrops() {
        start()
        say()
        sent.clear()
        voice.linkLost()
        settle()
        assertEquals(emptyList<Any>(), sent)
        assertFalse(audio.micOn)
        assertTrue(stts[0].closed)
    }

    @Test
    fun aTokenWantedWhileOfflineIsAskedForAgain() {
        offline = true // the link is down: the request is not queued, so it is not pending
        start(stt = listOf("elevenlabs", "azure"))
        voice.handle(TalkEnd(CONV))
        offline = false
        start(stt = listOf("elevenlabs", "azure")) // the connect's full round, then a talk spends the token again
        assertTrue(TokensWanted(listOf(0), emptyList()) in sent)
        assertTrue(TokensWanted(emptyList(), listOf(0)) in sent)
    }

    /** contracts/device/token_cases.json, which test_voice.py reads too. */
    @Test
    fun tokenCasesMatchPython() {
        val file =
            File(System.getProperty("clark.samples") ?: error("clark.samples is not set"))
                .resolveSibling("token_cases.json")
        val cases = Json.parseToJsonElement(file.readText()).jsonObject.getValue("cases").jsonArray
        assertEquals(5, cases.size)
        for (case in cases) {
            val c = case.jsonObject
            val v =
                PhoneVoice(
                    send = { true },
                    sendFrame = {},
                    audio = FakeAudio(),
                    stt = emptyMap(),
                    tts = emptyMap(),
                    log = { _, _ -> },
                    loop = loop,
                    io = { it.run() },
                    wall = { System.currentTimeMillis() },
                )
            fun entry(t: JsonElement): EntryToken? =
                when {
                    t is JsonNull -> null
                    t is JsonPrimitive -> token(t.content, region = "")
                    else -> token(t.jsonArray[0].jsonPrimitive.content, t.jsonArray[1].jsonPrimitive.long, region = "")
                }
            for (m in c.getValue("messages").jsonArray.map { it.jsonObject }) {
                val answers =
                    m["answers"]?.jsonObject?.let { a ->
                        Positions(
                            a.getValue("stt").jsonArray.map { it.jsonPrimitive.int },
                            a.getValue("tts").jsonArray.map { it.jsonPrimitive.int },
                        )
                    }
                v.handle(
                    Tokens(m.getValue("stt").jsonArray.map(::entry), m.getValue("tts").jsonArray.map(::entry), answers)
                )
            }
            settle()
            for ((key, margin) in listOf("usable" to 0L, "fresh" to TOKEN_MARGIN_SECONDS * 1000L)) {
                for ((kind, want) in c[key]?.jsonObject ?: continue) {
                    val expected = want.jsonArray.map { if (it is JsonNull) null else it.jsonPrimitive.content }
                    val got = expected.indices.map { v.token(kind, it, margin)?.token }
                    assertEquals("${c.getValue("name")} $key $kind", expected, got)
                }
            }
        }
    }

    @Test
    fun theStateAndTheWordsFollowTheSound() {
        fun now() = shown.last()!!.let { it.state to it.line }
        start()
        say(0, "one")
        say(1, "two")
        assertEquals("made, not heard yet", "listening" to null, now())
        voice.position(Position(0, 1, false))
        settle()
        assertEquals("speaking" to "one", now())
        voice.position(Position(0, 3, true))
        settle()
        assertEquals("the next sentence follows without a gap", "speaking", now().first)
        voice.position(Position(1, 1, false))
        settle()
        assertEquals("speaking" to "two", now())
        audio.earphones = true
        mic(LOUD)
        settle()
        assertEquals("paused", now().first)
    }

    @Test
    fun theLevelIsTheMicrophonesUnlessClarkSpeaks() {
        assertEquals(0.5f, level(ByteArray(640) { if (it % 2 == 0) 0 else 0x40 }), 0.001f)
        assertEquals(0f, level(ByteArray(0)), 0f)
        start(tts = listOf("azure"))
        mic(LOUD)
        settle()
        assertTrue(levels.last() > 0f)
        voice.mute(true)
        mic(LOUD)
        settle()
        assertEquals(0f, levels.last(), 0f)
        say()
        voice.position(Position(0, 1, false))
        settle()
        val before = levels.size
        mic(SILENCE)
        settle()
        assertEquals("the player reports it now", before, levels.size)
    }
}
