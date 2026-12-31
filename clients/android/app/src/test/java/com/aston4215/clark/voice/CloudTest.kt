package com.aston4215.clark.voice

import com.aston4215.clark.EntryToken
import com.aston4215.clark.ProviderEntry
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import okhttp3.Protocol
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.ByteString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** The cloud clients' parameters and timing maths, as tests/device/test_cloud.py (no socket is opened). */
private fun entryToken(value: String) = EntryToken(value, "2099-01-01T00:00:00Z")

class CloudTest {
    @Test
    fun elevenLabsUrls() {
        val stt = elevenLabsSttUrl(ProviderEntry("elevenlabs"), "sutkn_1")
        assertEquals("api.elevenlabs.io", stt.host)
        assertEquals("/v1/speech-to-text/realtime", stt.encodedPath)
        assertEquals(
            mapOf(
                "model_id" to "scribe_v3_live",
                "token" to "sutkn_1",
                "audio_format" to "pcm_16000",
                "language_code" to "ko",
                "commit_strategy" to "vad",
                "vad_silence_threshold_secs" to "0.3",
            ),
            stt.queryParameterNames.associateWith { stt.queryParameter(it) },
        )
        val tts = elevenLabsTtsUrl(ProviderEntry("elevenlabs", voice = "v 1"), "sutkn_2")
        assertEquals("/v1/text-to-speech/v%201/multi-stream-input", tts.encodedPath)
        assertEquals(
            mapOf(
                "single_use_token" to "sutkn_2",
                "model_id" to "eleven_flash_v2_5",
                "output_format" to "pcm_16000",
                "inactivity_timeout" to "180",
            ),
            tts.queryParameterNames.associateWith { tts.queryParameter(it) },
        )
    }

    @Test
    fun elevenLabsErrorKinds() {
        val refused = elevenLabsError("auth_error")
        val limit = elevenLabsError("session_time_limit_exceeded")
        val next = elevenLabsError("rate_limited")
        assertEquals(listOf(true, false, false), listOf(refused.refused, limit.refused, next.refused))
    }

    @Test
    fun alignmentMovesToTheSentenceAndCaps() {
        val alignment =
            Json.parseToJsonElement(
                    """{"chars":["a","b"," "],"charStartTimesMs":[0,100,200],"charDurationsMs":[100,100,50]}"""
                )
                .jsonObject
        // the second chunk starts 500 ms into the sentence; one character was aligned before it; the sentence has 2
        assertEquals(listOf(600 to 2, 700 to 2, 750 to 2) to 2, elevenLabsAlignment(alignment, 500, 1, 2))
        assertEquals(emptyList<Pair<Int, Int>>() to 1, elevenLabsAlignment(null, 0, 1, 2))
    }

    /** OkHttp's socket as the listener sees it; `script` runs as it opens (on the caller's thread). */
    private class FakeSocket : WebSocket {
        lateinit var listener: WebSocketListener
        val sent = mutableListOf<String>()
        var cancelled = false

        override fun request(): Request = Request.Builder().url("https://api.elevenlabs.io/").build()

        override fun queueSize() = 0L

        override fun send(text: String) = sent.add(text)

        override fun send(bytes: ByteString) = true

        override fun close(code: Int, reason: String?) = true

        override fun cancel() {
            cancelled = true
        }
    }

    private fun connect(
        socket: FakeSocket,
        script: (WebSocketListener) -> Unit,
    ): (Request, WebSocketListener) -> WebSocket = { _, listener ->
        socket.listener = listener
        script(listener)
        socket
    }

    private fun response(code: Int) =
        Response.Builder()
            .request(FakeSocket().request())
            .protocol(Protocol.HTTP_1_1)
            .code(code)
            .message("refused")
            .build()

    @Test
    fun elevenLabsSttListener() {
        val partials = mutableListOf<String>()
        val finals = mutableListOf<String>()
        val failures = mutableListOf<ProviderError>()
        val socket = FakeSocket()
        val stt =
            ElevenLabsStt(
                ProviderEntry("elevenlabs"),
                SttEvents(partials::add, finals::add, failures::add),
                connect(socket) { it.onMessage(socket, """{"message_type":"session_started","session_id":"x"}""") },
            )
        stt.start(entryToken("sutkn_1"))
        val l = socket.listener
        l.onMessage(socket, """{"message_type":"partial_transcript","text":"불"}""")
        l.onMessage(socket, """{"message_type":"warning","text":"ignored"}""")
        l.onMessage(socket, """{"message_type":"committed_transcript","text":"불 켜"}""")
        l.onMessage(socket, """{"message_type":"auth_error","error":"quoted request"}""")
        l.onFailure(socket, java.io.IOException("after the error"), null) // reported once
        assertEquals(listOf("불") to listOf("불 켜"), partials to finals)
        assertEquals(listOf("auth_error" to true), failures.map { it.message to it.refused })
        assertTrue(socket.cancelled)
        stt.close()

        // the first message is not session_started: the start fails with its kind
        val refused = FakeSocket()
        val e =
            assertThrows(ProviderError::class.java) {
                ElevenLabsStt(
                        ProviderEntry("elevenlabs"),
                        SttEvents({}, {}, {}),
                        connect(refused) { it.onMessage(refused, """{"message_type":"quota_exceeded"}""") },
                    )
                    .start(entryToken("sutkn_2"))
            }
        assertEquals("quota_exceeded" to false, e.message to e.refused)
        // a 401 at the handshake is a refused token
        val handshake = FakeSocket()
        val h =
            assertThrows(ProviderError::class.java) {
                ElevenLabsStt(
                        ProviderEntry("elevenlabs"),
                        SttEvents({}, {}, {}),
                        connect(handshake) { it.onFailure(handshake, java.io.IOException(), response(401)) },
                    )
                    .start(entryToken("sutkn_3"))
            }
        assertTrue(h.refused)
    }

    @Test
    fun elevenLabsTtsListener() {
        val socket = FakeSocket()
        val tts =
            ElevenLabsTts(
                ProviderEntry("elevenlabs", voice = "v"),
                connect(socket) { it.onOpen(socket, response(101)) },
            )
        tts.start(entryToken("sutkn_1"))
        val l = socket.listener
        val chunks = mutableListOf<Chunk>()
        val ends = mutableListOf<Pair<Int, ProviderError?>>()
        tts.say(0, "ab", chunks::add) { ends += 0 to it }
        tts.say(1, "cd", {}) { ends += 1 to it }
        assertEquals(
            listOf("""{"text":"ab ","context_id":"s0","flush":true}""", """{"context_id":"s0","close_context":true}"""),
            socket.sent.take(2),
        )
        val audio = java.util.Base64.getEncoder().encodeToString(ByteArray(3200)) // 100 ms
        l.onMessage(
            socket,
            """{"audio":"$audio","contextId":"s0","alignment":{"chars":["a"],"charStartTimesMs":[0],"charDurationsMs":[50]}}""",
        )
        l.onMessage(socket, """{"isFinal":true,"contextId":"s0"}""")
        assertEquals(listOf(listOf(50 to 1)), chunks.map { it.timings })
        assertEquals(listOf<Pair<Int, ProviderError?>>(0 to null), ends)
        l.onMessage(socket, """{"error":"some text that is never kept"}""") // every sentence in progress fails
        assertEquals(listOf(1, "error"), listOf(ends[1].first, ends[1].second!!.message))
        assertTrue(socket.cancelled)

        val closed = FakeSocket()
        val second =
            ElevenLabsTts(
                ProviderEntry("elevenlabs", voice = "v"),
                connect(closed) { it.onOpen(closed, response(101)) },
            )
        second.start(entryToken("sutkn_2"))
        var end: ProviderError? = null
        second.say(0, "ab", {}) { end = it }
        closed.listener.onClosing(closed, 1008, "policy") // the token was refused
        assertTrue(end!!.refused && !end!!.idle)
        second.say(1, "cd", {}) { end = it } // closed between two sentences, as after ELEVENLABS_IDLE_SECONDS
        assertTrue(end!!.idle && !end!!.refused)
    }

    @Test
    fun azureTurnsNeverStrandASentence() {
        val turns = AzureTurns()
        val cut = turns.asked()
        assertTrue("a cut with no sentence being said stops nothing", !turns.cancel())
        assertEquals("cut before its turn: no turn", null, turns.begin(cut))

        val asked = turns.asked()
        val items = turns.begin(asked)!!
        assertTrue("no cut yet: the synthesis that started is the sentence's", turns.live(asked))
        turns.put("chunk")
        assertTrue("a cut during its turn ends it", turns.cancel())
        assertTrue("a cut while it started: the synthesis is stopped again after the start", !turns.live(asked))
        turns.put("late chunk of the stopped synthesis")
        assertEquals(listOf<Any>("chunk", AzureTurns.End), items.toList())
        turns.done()

        val next = turns.begin(turns.asked())!!
        turns.put("its own")
        assertEquals(listOf<Any>("its own"), next.toList())
    }

    @Test
    fun azureTurnsClosedEndWithAnError() {
        // a closed (failed) provider ends every sentence still on it with an error, never as said (D-I1)
        val turns = AzureTurns()
        val asked = turns.asked()
        val items = turns.begin(asked)!!
        val waiting = turns.asked() // a sentence asked for, waiting for its turn
        turns.close()
        assertTrue(items.single() is ProviderError)
        assertEquals("cut before its turn: no turn", null, turns.begin(waiting))
        assertTrue("and it knows why", turns.closed)
    }

    @Test
    fun singleUseIsTheClientsOwn() {
        val entry = ProviderEntry("elevenlabs")
        val events = SttEvents({}, {}, {})
        assertEquals(
            listOf(true, true, false, false),
            listOf(
                ElevenLabsStt(entry, events).singleUse,
                ElevenLabsTts(entry).singleUse,
                AzureStt(entry, events).singleUse,
                AzureTts(entry).singleUse,
            ),
        )
    }

    @Test
    fun azureWordBoundary() {
        // a word at 1.2 s lasting 300 ms, the characters 5..7: heard once 1500 ms played
        assertEquals(1500 to 8, azureWordTiming(12_000_000, 3_000_000, 5, 3))
    }
}
