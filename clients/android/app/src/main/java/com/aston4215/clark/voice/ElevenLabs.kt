package com.aston4215.clark.voice

import com.aston4215.clark.ELEVENLABS_BACKLOG_PACE_SECONDS
import com.aston4215.clark.ELEVENLABS_CHUNK_BYTES
import com.aston4215.clark.ELEVENLABS_IDLE_SECONDS
import com.aston4215.clark.ELEVENLABS_VAD_SILENCE_SECONDS
import com.aston4215.clark.EntryToken
import com.aston4215.clark.ProviderEntry
import com.aston4215.clark.link.PING_SECONDS
import com.aston4215.clark.link.http
import java.util.Base64
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.concurrent.thread
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import okhttp3.HttpUrl
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener
import okio.Buffer

/*
 * ElevenLabs over OkHttp's WebSocket, as clients/windows/src/clark/device/cloud.py (checked against the providers' docs on 2026-12-10;
 * no keyed call was made):
 * - Realtime STT: wss://api.elevenlabs.io/v1/speech-to-text/realtime with `model_id`, `token` (single use),
 *   `audio_format`, `language_code`, `commit_strategy` = vad and `vad_silence_threshold_secs`; `session_started` first,
 *   then `partial_transcript` / `committed_transcript`; errors as their own message types; audio up as
 *   `input_audio_chunk` with `audio_base_64` (https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime,
 *   .../speech-to-text/realtime/event-reference).
 * - TTS: wss://api.elevenlabs.io/v1/text-to-speech/{voice}/multi-stream-input with `single_use_token`, `model_id`,
 *   `output_format`, `inactivity_timeout`; one context per sentence (`context_id`, `flush`, `close_context`), answered
 *   with `audio` + `alignment` (times relative to the chunk) and `isFinal` per `contextId`
 *   (https://elevenlabs.io/docs/api-reference/text-to-speech/v-1-text-to-speech-voice-id-multi-stream-input).
 */

const val ELEVENLABS_STT_MODEL = "scribe_v3_live" // an entry without `model`
const val ELEVENLABS_TTS_MODEL = "eleven_flash_v2_5"
private const val LANGUAGE = "ko"

/**
 * ElevenLabs realtime STT's documented error message types; any other type is informational and ignored. Refused: a new
 * token is asked for. Every one of them goes to the next entry at once.
 */
val ELEVENLABS_ERRORS =
    setOf(
        "error",
        "auth_error",
        "quota_exceeded",
        "commit_throttled",
        "unaccepted_terms",
        "rate_limited",
        "queue_overflow",
        "resource_exhausted",
        "session_time_limit_exceeded",
        "input_error",
        "invalid_request",
        "chunk_size_exceeded",
        "insufficient_audio_activity",
        "transcriber_error",
    )
val ELEVENLABS_REFUSED = setOf("auth_error", "unaccepted_terms")

/** The pings keep a quiet socket honest, as the link's (Link.kt). */
private val sockets = http.newBuilder().pingInterval(PING_SECONDS, TimeUnit.SECONDS).build()

private fun base() = HttpUrl.Builder().scheme("https").host("api.elevenlabs.io") // OkHttp opens https as wss

fun elevenLabsSttUrl(entry: ProviderEntry, token: String): HttpUrl =
    base()
        .addPathSegments("v1/speech-to-text/realtime")
        .addQueryParameter("model_id", entry.model ?: ELEVENLABS_STT_MODEL)
        .addQueryParameter("token", token)
        .addQueryParameter("audio_format", "pcm_$RATE")
        .addQueryParameter("language_code", LANGUAGE)
        .addQueryParameter("commit_strategy", "vad")
        .addQueryParameter("vad_silence_threshold_secs", ELEVENLABS_VAD_SILENCE_SECONDS.toString())
        .build()

fun elevenLabsTtsUrl(entry: ProviderEntry, token: String): HttpUrl =
    base()
        .addPathSegments("v1/text-to-speech")
        .addPathSegment(entry.voice ?: "")
        .addPathSegment("multi-stream-input")
        .addQueryParameter("single_use_token", token)
        .addQueryParameter("model_id", entry.model ?: ELEVENLABS_TTS_MODEL)
        .addQueryParameter("output_format", "pcm_$RATE")
        .addQueryParameter("inactivity_timeout", ELEVENLABS_IDLE_SECONDS.toString())
        .build()

/** Never the message's text: it may quote the request. */
fun elevenLabsError(type: String) = ProviderError(type, type in ELEVENLABS_REFUSED)

/** A handshake refused with 401/403 is a refused token; any other connection failure goes to the next entry. */
private fun connectionError(response: Response?) =
    if (response != null) {
        ProviderError("handshake ${response.code}", refused = response.code in setOf(401, 403))
    } else {
        ProviderError("closed")
    }

private fun JsonObject.text(key: String) = this[key]?.jsonPrimitive?.contentOrNull

/**
 * ElevenLabs' per-chunk character times as (ms from the sentence start, characters heard by then): a character counts
 * once it finished playing; capped at the sentence's length (the trailing space sent with it). Returns the timings and
 * the characters aligned so far.
 */
fun elevenLabsAlignment(alignment: JsonObject?, atMs: Int, chars: Int, limit: Int): Pair<List<Pair<Int, Int>>, Int> {
    val starts = alignment?.get("charStartTimesMs")?.jsonArray.orEmpty()
    val durations = alignment?.get("charDurationsMs")?.jsonArray.orEmpty()
    var heard = chars
    val timings =
        starts.zip(durations).map { (start, duration) ->
            heard = minOf(heard + 1, limit)
            atMs + (start.jsonPrimitive.intOrNull ?: 0) + (duration.jsonPrimitive.intOrNull ?: 0) to heard
        }
    return timings to heard
}

/** `connect` opens the socket (OkHttp; a fake in the tests). */
class ElevenLabsStt(
    private val entry: ProviderEntry,
    private val events: SttEvents,
    private val connect: (Request, WebSocketListener) -> WebSocket = sockets::newWebSocket,
) : Stt {
    override val name = "elevenlabs"
    override val singleUse = true // its token is spent when its socket opens: the device asks for a new one at once
    private var ws: WebSocket? = null
    private val fed = LinkedBlockingQueue<ByteArray>() // for the sender thread
    private val failed = AtomicBoolean(false) // reported once; set by close too, so nothing is reported after it

    override fun start(token: EntryToken?) {
        val first = LinkedBlockingQueue<Any>() // the first message, or the failure before it
        var seen = false // the listener's own: only the first message goes to `first`
        ws =
            connect(
                Request.Builder().url(elevenLabsSttUrl(entry, token?.token.orEmpty())).build(),
                object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) {
                        if (!seen) {
                            seen = true
                            return first.put(text)
                        }
                        val message = Json.parseToJsonElement(text).jsonObject
                        when (val type = message.text("message_type")) {
                            "partial_transcript" -> events.partial(message.text("text") ?: "")
                            "committed_transcript" -> events.final(message.text("text") ?: "")
                            in ELEVENLABS_ERRORS -> fail(elevenLabsError(type!!))
                        }
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(1000, null)
                        end(ProviderError("closed $code"))
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
                        end(connectionError(response))

                    private fun end(e: ProviderError) = if (seen) fail(e) else first.put(e)
                },
            )
        val got = first.take()
        if (got is ProviderError) throw got
        val type = Json.parseToJsonElement(got as String).jsonObject.text("message_type")
        if (type != "session_started") {
            failed.set(true) // reported here, not by the listener
            ws?.cancel()
            throw elevenLabsError(type ?: "unknown")
        }
        thread(name = "clark-elevenlabs-stt") { send() }
    }

    private fun fail(e: ProviderError) {
        if (failed.compareAndSet(false, true)) {
            ws?.cancel()
            events.failed(e)
        }
    }

    override fun feed(pcm: ByteArray) = fed.put(pcm)

    override fun renew(token: EntryToken) {} // single use: spent at start

    /**
     * Live 20 ms frames go up as they come; a backlog (the utterance replayed to the provider taking over) in
     * ELEVENLABS_CHUNK_BYTES messages, ELEVENLABS_BACKLOG_PACE_SECONDS apart, as ElevenLabs' streaming example sends a
     * file.
     */
    private fun send() {
        val audio = Buffer() // fed, not sent yet
        while (!failed.get()) {
            if (audio.size == 0L) audio.write(fed.take())
            while (true) audio.write(fed.poll() ?: break)
            if (failed.get() || audio.size == 0L) continue
            val pcm = audio.readByteArray(minOf(audio.size, ELEVENLABS_CHUNK_BYTES.toLong()))
            val message = buildJsonObject {
                put("message_type", "input_audio_chunk")
                put("commit", false)
                put("sample_rate", RATE)
                put("audio_base_64", Base64.getEncoder().encodeToString(pcm))
            }
            if (ws?.send(message.toString()) != true) return // closed: the listener reports it
            if (audio.size >= ELEVENLABS_CHUNK_BYTES)
                Thread.sleep((ELEVENLABS_BACKLOG_PACE_SECONDS * 1000).toLong()) // a backlog: paced
        }
    }

    override fun close() {
        failed.set(true)
        fed.put(ByteArray(0)) // wakes the sender, which sees `failed`
        ws?.close(1000, null)
    }
}

class ElevenLabsTts(
    private val entry: ProviderEntry,
    private val connect: (Request, WebSocketListener) -> WebSocket = sockets::newWebSocket,
) : Tts {
    override val name = "elevenlabs"
    override val singleUse = true // its token is spent when its socket opens: the device asks for a new one at once
    @Volatile private var ws: WebSocket? = null

    private class Context(val limit: Int, val onChunk: (Chunk) -> Unit, val onEnd: (ProviderError?) -> Unit) {
        var atMs = 0 // audio before this chunk
        var chars = 0 // characters aligned so far
    }

    private val contexts = ConcurrentHashMap<String, Context>()
    @Volatile private var closed = false

    override fun start(token: EntryToken?) {
        val opened = LinkedBlockingQueue<Any>()
        ws =
            connect(
                Request.Builder().url(elevenLabsTtsUrl(entry, token?.token.orEmpty())).build(),
                object : WebSocketListener() {
                    override fun onOpen(webSocket: WebSocket, response: Response) = opened.put(true)

                    override fun onMessage(webSocket: WebSocket, text: String) {
                        val message = Json.parseToJsonElement(text).jsonObject
                        if ("error" in message) { // the TTS socket documents no error format: its text is never kept
                            webSocket.cancel()
                            return end(ProviderError("error"))
                        }
                        val id = message.text("contextId") ?: return
                        val context = contexts[id] ?: return
                        message
                            .text("audio")
                            ?.takeIf { it.isNotEmpty() }
                            ?.let {
                                val pcm = Base64.getDecoder().decode(it)
                                val alignment = message["alignment"]?.takeIf { a -> a is JsonObject }?.jsonObject
                                val (timings, chars) =
                                    elevenLabsAlignment(alignment, context.atMs, context.chars, context.limit)
                                context.chars = chars
                                context.atMs += pcm.size * 1000 / (2 * RATE)
                                context.onChunk(Chunk(pcm, timings))
                            }
                        if (message["isFinal"]?.jsonPrimitive?.booleanOrNull == true)
                            contexts.remove(id)?.onEnd?.invoke(null)
                    }

                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(1000, null)
                        end(ProviderError("closed $code", refused = code == 1008)) // e.g. after ELEVENLABS_IDLE_SECONDS
                    }

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) {
                        val e = connectionError(response)
                        opened.put(e)
                        end(e)
                    }
                },
            )
        val got = opened.take()
        if (got is ProviderError) throw got
    }

    /** Every sentence in progress fails with `e`; the next one finds the socket closed (`idle`: it is opened again). */
    private fun end(e: ProviderError) {
        ws = null
        if (closed) return
        for (id in contexts.keys.toList()) contexts.remove(id)?.onEnd?.invoke(e)
    }

    override fun say(seq: Int, text: String, onChunk: (Chunk) -> Unit, onEnd: (ProviderError?) -> Unit) {
        val socket = ws ?: return onEnd(ProviderError("closed", idle = true))
        val id = "s$seq"
        contexts[id] = Context(text.length, onChunk, onEnd)
        val sent =
            socket.send(
                buildJsonObject {
                    put("text", "$text ")
                    put("context_id", id)
                    put("flush", true)
                }
                    .toString()
            ) &&
                socket.send(
                    buildJsonObject {
                        put("context_id", id)
                        put("close_context", true)
                    }
                        .toString()
                )
        if (!sent) contexts.remove(id)?.onEnd?.invoke(ProviderError("closed"))
    }

    /** Closes every context in progress; their sentences end. */
    override fun cancel() {
        for (id in contexts.keys.toList()) {
            contexts.remove(id)?.onEnd?.invoke(null)
            ws?.send(
                buildJsonObject {
                    put("context_id", id)
                    put("close_context", true)
                }
                    .toString()
            )
        }
    }

    override fun renew(token: EntryToken) {}

    override fun close() {
        closed = true
        ws?.let {
            it.send(buildJsonObject { put("close_socket", true) }.toString())
            it.close(1000, null)
        }
    }
}
