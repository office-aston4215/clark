package com.aston4215.clark.ui.desktop

import com.aston4215.clark.ui.flag
import java.io.BufferedReader
import java.io.File
import java.io.Writer
import java.net.InetAddress
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.nio.channels.FileChannel
import java.nio.channels.FileLock
import java.nio.file.StandardOpenOption
import java.security.MessageDigest
import java.security.SecureRandom
import java.util.HexFormat
import javax.crypto.Mac
import javax.crypto.spec.SecretKeySpec
import kotlin.concurrent.thread
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.update
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.floatOrNull
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.longOrNull
import kotlinx.serialization.json.put

/*
 * The overlay channel's app side (the device side and the message shapes are documented once, in
 * clients/windows/src/clark/device/overlay.py). The app listens on 127.0.0.1, an ephemeral port, and writes
 * {"port", "token"} to %LOCALAPPDATA%\Clark\overlay.json. A peer is trusted only after the handshake: it sends
 * {"type":"hello","nonce"}, the app answers {"type":"proof","nonce","mac": mac("app", its nonce)}, and the peer must
 * answer {"type":"auth","mac": mac("device", the app's nonce)}. Then the peer sends device / show / hide / open and the
 * app sends press / shown / active. The `browser` process is a peer too: browser / tabs / frame, and watch / act / mouse /
 * key / text / compose back (core/src/clark/browser/live.py).
 */

private val json = Json { ignoreUnknownKeys = true }

fun clarkDir(): File = File(System.getenv("LOCALAPPDATA") ?: error("LOCALAPPDATA is not set"), "Clark")

/** Hex HMAC-SHA256 keyed by [token] over "label:nonce" (overlay.py's `mac`). */
fun mac(token: String, label: String, nonce: String): String =
    Mac.getInstance("HmacSHA256").run {
        init(SecretKeySpec(token.toByteArray(), "HmacSHA256"))
        HexFormat.of().formatHex(doFinal("$label:$nonce".toByteArray()))
    }

private fun nonce(bytes: Int = 16): String =
    HexFormat.of().formatHex(ByteArray(bytes).also { SecureRandom().nextBytes(it) })

private fun same(a: String, b: String) = MessageDigest.isEqual(a.toByteArray(), b.toByteArray())

private fun Writer.line(o: JsonObject) {
    write(o.toString())
    write("\n")
    flush()
}

private fun BufferedReader.message(): JsonObject = json.parseToJsonElement(readLine() ?: error("closed")).jsonObject

private fun JsonObject.str(k: String): String? = (this[k] as? JsonPrimitive)?.takeIf { it.isString }?.content

/**
 * A card a peer asked for; [came] is when its tag first showed (a replaced card keeps it, but for a notification, whose
 * change is a new one), [from] the peer.
 */
data class Card(
    val tag: String,
    val kind: String,
    val data: JsonObject,
    val came: Long = System.currentTimeMillis(),
    val from: Writer? = null,
) {
    fun str(k: String): String? = data.str(k)

    fun long(k: String): Long? = (data[k] as? JsonPrimitive)?.longOrNull

    fun flag(k: String): Boolean = (data[k] as? JsonPrimitive)?.booleanOrNull ?: false

    /** The buttons' ids and labels. */
    val buttons: List<Pair<String, String>>
        get() =
            (data["buttons"] as? JsonArray).orEmpty().map {
                it.jsonObject.str("id").orEmpty() to it.jsonObject.str("label").orEmpty()
            }
}

/**
 * The channel's listener. [cards] is what the device shows now, oldest first; [press] and [shown] answer it. [onOpen]
 * runs when a peer asks for the main window (a click on a toast, a second launch of the app), at a place of [PLACES] or
 * as it is. [onReport] shows a local HTML or PDF file, made by the named Agent, on the Browser page; it gives why it
 * could not, or null. [agents] is that page's side of the `browser` process, which is a peer of its own.
 */
class OverlayServer(
    private val onOpen: (place: String?) -> Unit,
    private val file: File = File(clarkDir(), "overlay.json"),
    private val agents: LiveTabs? = null,
    private val onReport: (File, String?) -> String? = { _, _ -> "no Browser page." },
) {
    private val token = nonce(32)
    private val _cards = MutableStateFlow<List<Card>>(emptyList())
    val cards: StateFlow<List<Card>> = _cards
    private val _level = MutableStateFlow(0f)
    /** The talk's sound now, 0..1: Clark's voice while he speaks, else the microphone. */
    val level: StateFlow<Float> = _level
    @Volatile private var device: Writer? = null
    /**
     * The owner is in the main window: the device shows no reports then (the chat reads them there; a card would only
     * flash until that read).
     */
    @Volatile
    var active = false
        set(on) {
            field = on
            tellActive()
        }

    private fun tellActive() =
        send(
            buildJsonObject {
                put("type", "active")
                put("value", active)
            }
        )

    fun start() {
        val server = ServerSocket(0, 50, InetAddress.getLoopbackAddress())
        writeWhole(
            file,
            buildJsonObject {
                put("port", server.localPort)
                put("token", token)
            }
                .toString(),
        )
        file.deleteOnExit()
        thread(name = "clark-overlay", isDaemon = true) {
            while (true) {
                val socket = server.accept()
                thread(name = "clark-overlay-peer", isDaemon = true) { runCatching { serve(socket) } }
            }
        }
    }

    private fun serve(socket: Socket): Unit = socket.use {
        val reader = it.getInputStream().bufferedReader()
        val writer = it.getOutputStream().bufferedWriter()
        it.soTimeout = 5000 // the handshake's bound
        val theirs = reader.message().takeIf { m -> m.str("type") == "hello" }?.str("nonce") ?: return
        if (theirs.length < 32) return
        val mine = nonce()
        writer.line(
            buildJsonObject {
                put("type", "proof")
                put("nonce", mine)
                put("mac", mac(token, "app", theirs))
            }
        )
        val auth = reader.message()
        if (auth.str("type") != "auth" || !same(auth.str("mac").orEmpty(), mac(token, "device", mine))) return
        it.soTimeout = 0
        val toBrowser: (JsonObject) -> Unit = { o -> writer.line(o) }
        try {
            while (true) {
                val m = reader.message()
                val tag = m.str("tag")
                when (m.str("type")) {
                    "device" -> {
                        device = writer
                        tellActive()
                    }
                    "open" -> onOpen(m.str("place")?.takeIf { p -> p in PLACES })
                    "report" ->
                        writer.line(
                            buildJsonObject {
                                put("type", "report")
                                put("problem", onReport(File(m.str("path").orEmpty()), m.str("by")))
                            }
                        )
                    "browser" -> agents?.connected(toBrowser)
                    "tabs",
                    "frame",
                    "signin" -> agents?.take(m)
                    "level" -> _level.value = (m["value"] as? JsonPrimitive)?.floatOrNull?.coerceIn(0f, 1f) ?: 0f
                    "show" ->
                        if (tag != null) {
                            val kind = m.str("kind") ?: continue
                            _cards.update { list ->
                                val came =
                                    list.firstOrNull { c -> c.tag == tag && kind !in NOTICES }?.came
                                        ?: System.currentTimeMillis()
                                val card = Card(tag, kind, m, came, writer)
                                if (list.any { c -> c.tag == tag }) list.map { c -> if (c.tag == tag) card else c }
                                else list + card
                            }
                        }
                    "hide" ->
                        if (tag != null) {
                            _cards.update { list -> list.filter { c -> c.tag != tag } }
                            if (tag == "talk") _level.value = 0f
                        }
                }
            }
        } finally {
            agents?.gone(toBrowser)
            _cards.update { list ->
                list.filter { c -> c.from !== writer || c.flag("keep") }
            } // a peer's cards go with it; it falls back to native toasts
            if (device === writer) {
                device = null
                _level.value = 0f
            }
        }
    }

    private fun send(o: JsonObject, to: Writer? = device) {
        val w = to ?: return
        runCatching { synchronized(w) { w.line(o) } }
    }

    /** The owner closed a card whose peer is gone (`keep`): nobody else would hide it. */
    fun drop(card: Card) {
        if (card.flag("keep")) _cards.update { list -> list - card }
    }

    fun press(tag: String, button: String) =
        send(
            buildJsonObject {
                put("type", "press")
                put("tag", tag)
                put("button", button)
            }
        )

    /**
     * The [card] is on screen: tells the peer that sent it, with its show's nonce (the control notice, which comes over
     * a connection of its own from whichever process takes control, counts only on this).
     */
    fun shown(card: Card) =
        send(
            buildJsonObject {
                put("type", "shown")
                put("tag", card.tag)
                put("nonce", card.str("nonce").orEmpty())
            },
            card.from,
        )
}

/** Where a toast's click opens the app; also its argument, `--chat` or `--approval` (toast.py `open_app`). */
val PLACES = setOf("chat", "approval")

private var held: Pair<FileChannel, FileLock>? = null

/**
 * One app per user: true when another instance runs, after asking it to show its window (this one then exits). The lock
 * is `%LOCALAPPDATA%\Clark\ui.lock`, held for this process's life.
 */
fun handOff(dir: File = clarkDir(), place: String? = null): Boolean {
    dir.mkdirs()
    val channel = FileChannel.open(File(dir, "ui.lock").toPath(), StandardOpenOption.CREATE, StandardOpenOption.WRITE)
    fun taken(): Boolean =
        runCatching { channel.tryLock() }
            .getOrNull()
            ?.let {
                held = channel to it
                true
            } ?: false
    if (taken()) return false
    repeat(10) { // the other instance may still be starting its listener, or be ending
        if (runCatching { askToOpen(File(dir, "overlay.json"), place) }.isSuccess) {
            channel.close()
            return true
        }
        Thread.sleep(300)
        if (taken()) return false
    }
    channel.close()
    return true
}

/** The peer side of the handshake, then {"type":"open"}, at [place]. */
fun askToOpen(file: File, place: String? = null) {
    val c = json.parseToJsonElement(file.readText()).jsonObject
    val port = c.getValue("port").jsonPrimitive.int
    require(port in 1024..65535) { "overlay.json names port $port" }
    val token = c.getValue("token").jsonPrimitive.content
    Socket().use {
        it.connect(InetSocketAddress(InetAddress.getLoopbackAddress(), port), 2000)
        it.soTimeout = 5000
        val reader = it.getInputStream().bufferedReader()
        val writer = it.getOutputStream().bufferedWriter()
        val mine = nonce()
        writer.line(
            buildJsonObject {
                put("type", "hello")
                put("nonce", mine)
            }
        )
        val proof = reader.message()
        check(proof.str("type") == "proof" && same(proof.str("mac").orEmpty(), mac(token, "app", mine))) {
            "not Clark's listener"
        }
        writer.line(
            buildJsonObject {
                put("type", "auth")
                put("mac", mac(token, "device", proof.str("nonce").orEmpty()))
            }
        )
        writer.line(
            buildJsonObject {
                put("type", "open")
                put("place", place.orEmpty())
            }
        )
    }
}
