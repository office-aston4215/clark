package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.unit.Density
import com.aston4215.clark.ui.Connector
import com.aston4215.clark.ui.LocalTiles
import com.aston4215.clark.ui.Tile
import com.aston4215.clark.ui.Token
import com.aston4215.clark.ui.Transport
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.mapTile
import com.aston4215.clark.ui.newSealKey
import java.awt.Color
import java.awt.image.BufferedImage
import java.io.ByteArrayOutputStream
import java.io.File
import javax.imageio.ImageIO
import kotlin.coroutines.ContinuationInterceptor
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.jetbrains.skia.EncodedImageFormat

/**
 * Screens rendered to PNG from fixture data, to set beside the mockups (`gradlew :ui-desktop:test --tests *ShotTest*`,
 * out in `build/shots`). A fixture is `src/test/resources/shots/<view>.json`: the view's data, or for the feed
 * `{"items": [...], "state": {...}}`; `<view>@<arg>.json` answers a watch whose first arg value is `<arg>`. A call
 * answers `calls/<op>.json`, or `{}`.
 */
class Fixtures(
    private val dir: String = "/shots",
    /** Replaces a fixture's text (e.g. the feed with the stop on). */
    private val edit: (String, String) -> String = { _, text -> text },
    /** Closes the socket this long after it opened, with this code (the disconnected and outdated states). */
    private val closeAfter: Pair<Long, Int>? = null,
    /** False: a call gets no answer, so what waits on it stays loading. */
    private val answers: Boolean = true,
    /** The op answered with a refusal. */
    private val refuses: String? = null,
    /** Every call the app made, for a test that uses the screen. */
    val calls: MutableList<JsonObject> = java.util.concurrent.CopyOnWriteArrayList(),
) : Connector {
    /** The open watches: request to view. */
    val watching: MutableMap<String, String> = java.util.concurrent.ConcurrentHashMap()
    /** Ops that get no answer before their [release]. */
    val holds: MutableSet<String> = java.util.concurrent.CopyOnWriteArraySet()
    private val held = java.util.concurrent.ConcurrentHashMap<String, () -> Unit>()
    private var closed: (Int, String) -> Unit = { _, _ -> }

    fun release(op: String) {
        holds -= op
        held.remove(op)?.invoke()
    }

    /** False: each new connection is lost before its welcome. */
    @Volatile var reachable = true

    /** The connection is lost; the app makes another after a second. */
    fun drop() {
        held.clear()
        closed(1006, "")
    }

    private fun read(name: String): String? =
        Fixtures::class.java.getResource("$dir/$name.json")?.readText()?.let { edit(name, it) }

    override fun open(onText: (String) -> Unit, onClosed: (Int, String) -> Unit): Transport =
        object : Transport {
            init {
                closed = onClosed
                if (!reachable) Thread { onClosed(1006, "") }.start()
                closeAfter?.let { (ms, code) ->
                    Thread {
                        Thread.sleep(ms)
                        onClosed(code, "update the app (protocol 99.0.0)")
                    }
                        .start()
                }
            }

            override fun send(text: String): Boolean {
                if (!reachable) return true
                val m = Json.parseToJsonElement(text).jsonObject
                val request = m["request"]?.jsonPrimitive?.content
                when (m["type"]?.jsonPrimitive?.content) {
                    "hello" -> onText("""{"type":"welcome","seal_key":"${newSealKey().second}"}""")
                    "watch" -> {
                        val view = m.getValue("view").jsonPrimitive.content
                        watching[request!!] = view
                        val arg =
                            (m["args"] as? JsonObject)?.values?.firstOrNull()?.let {
                                runCatching { it.jsonPrimitive.content }.getOrNull()
                            }
                        val data = arg?.let { read("$view@$it") } ?: read(view) ?: return true
                        onText(
                            if (view == "feed")
                                """{"type":"feed","request":"$request",${data.trim().removePrefix("{")}"""
                            else """{"type":"view","request":"$request","data":$data}"""
                        )
                    }
                    "unwatch" -> watching.remove(request!!)
                    "call" ->
                        if (answers) {
                            calls += m
                            val op = m.getValue("op").jsonPrimitive.content
                            val answer = {
                                if (op == refuses)
                                    onText(
                                        """{"type":"result","request":"$request","ok":false,"code":"refused","message":"Clark refused it"}"""
                                    )
                                else
                                    onText(
                                        """{"type":"result","request":"$request","ok":true,"data":${read("calls/$op") ?: "{}"}}"""
                                    )
                            }
                            if (op in holds) held[op] = answer else answer()
                        }
                }
                return true
            }

            override fun close() {}
        }
}

/** Stands in for the map's server: a street round each tile; with CLARK_REAL_MAP set, the server's own. */
private suspend fun drawnTile(t: Tile): ByteArray? =
    if (System.getenv("CLARK_REAL_MAP") != null) mapTile(t)
    else
        ByteArrayOutputStream()
            .also { out ->
                ImageIO.write(
                    BufferedImage(256, 256, BufferedImage.TYPE_INT_RGB).apply {
                        createGraphics().run {
                            color = Color(0xF2, 0xEF, 0xE9)
                            fillRect(0, 0, 256, 256)
                            color = Color(0xB0, 0xB0, 0xB0)
                            drawRect(0, 0, 255, 255)
                            dispose()
                        }
                    },
                    "png",
                    out,
                )
            }
            .toByteArray()

/**
 * A busy computer can spend a whole settle on its first frame, before what that frame laid out or asked for has shown.
 */
private const val MIN_FRAMES = 8

/**
 * Renders [content] at [width] x [height] dp (density 1, so 1 dp = 1 px as in the mockups) after [settleMs]; [use] then
 * acts on it, its second argument letting it settle and, with a name, saving a picture.
 */
fun shot(
    name: String,
    width: Int,
    height: Int,
    settleMs: Long = 2500,
    fixtures: Fixtures = Fixtures(),
    use: suspend (ImageComposeScene, suspend (String?) -> Unit) -> Unit = { _, _ -> },
    content: @Composable (UiClient) -> Unit,
) =
    runBlocking(Dispatchers.Main) {
        val scope = CoroutineScope(SupervisorJob() + Dispatchers.Default)
        val client = UiClient(fixtures, { Token("t", Long.MAX_VALUE / 4, "dev") }, scope).also { it.start() }
        val scene =
            ImageComposeScene(width, height, Density(1f), coroutineContext[ContinuationInterceptor]!!) {
                CompositionLocalProvider(LocalTiles provides ::drawnTile) { content(client) }
            }
        try {
            val start = System.nanoTime()
            suspend fun settle(ms: Long, save: String?) {
                val from = System.nanoTime()
                var image = scene.render(from - start)
                var frames = 1
                while ((System.nanoTime() - from) / 1_000_000 < ms || frames < MIN_FRAMES) {
                    // effects run here, on the thread that renders, as in the app: another thread's scroll broke the
                    // layout
                    delay(50)
                    image = scene.render(System.nanoTime() - start)
                    frames++
                }
                if (save == null) return
                val out = File("build/shots/$save.png").apply { parentFile.mkdirs() }
                out.writeBytes(image.encodeToData(EncodedImageFormat.PNG)!!.bytes)
            }
            settle(settleMs, name)
            use(scene) { settle(400, it) }
        } finally {
            scene.close()
            scope.cancel()
        }
    }
