package com.aston4215.clark.ui.desktop

import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.unit.Density
import java.io.File
import java.net.InetAddress
import java.net.Socket
import java.nio.file.Files
import kotlin.coroutines.ContinuationInterceptor
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFailsWith
import kotlin.test.assertFalse
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.jetbrains.skia.Bitmap

/** The overlay channel's app side against a stand-in device (overlay.py's handshake and messages). */
class OverlayTest {
    private fun channel(dir: File): Pair<Int, String> {
        val o = Json.parseToJsonElement(File(dir, "overlay.json").readText()).jsonObject
        return o.getValue("port").jsonPrimitive.content.toInt() to o.getValue("token").jsonPrimitive.content
    }

    private fun waitFor(what: () -> Boolean) {
        repeat(100) {
            if (what()) return
            Thread.sleep(20)
        }
    }

    @Test
    fun aDeviceWithTheTokenShowsCardsAndGetsShownWithTheNonce() {
        val dir = Files.createTempDirectory("overlay").toFile()
        val opened = java.util.concurrent.CopyOnWriteArrayList<String>()
        val server =
            OverlayServer(onOpen = { opened += it ?: "as it is" }, file = File(dir, "overlay.json")).also { it.start() }
        val (port, token) = channel(dir)
        Socket(InetAddress.getLoopbackAddress(), port).use { s ->
            val r = s.getInputStream().bufferedReader()
            val w = s.getOutputStream().bufferedWriter()
            fun send(line: String) {
                w.write(line)
                w.write("\n")
                w.flush()
            }
            val mine = "ab".repeat(16)
            send("""{"type":"hello","nonce":"$mine"}""")
            val proof = Json.parseToJsonElement(r.readLine()).jsonObject
            assertEquals(mac(token, "app", mine), proof.getValue("mac").jsonPrimitive.content)
            send("""{"type":"auth","mac":"${mac(token, "device", proof.getValue("nonce").jsonPrimitive.content)}"}""")
            server.active = true // before the device names itself: told then
            send("""{"type":"device"}""")
            assertEquals("""{"type":"active","value":true}""", r.readLine())
            server.active = false
            assertEquals("""{"type":"active","value":false}""", r.readLine())
            send("""{"type":"show","tag":"notice","nonce":"n1","kind":"notice","until":1}""")
            waitFor { server.cards.value.isNotEmpty() }
            val card = server.cards.value.single()
            server.shown(card)
            assertEquals("""{"type":"shown","tag":"notice","nonce":"n1"}""", r.readLine())
            server.press("notice", "x")
            assertEquals("""{"type":"press","tag":"notice","button":"x"}""", r.readLine())
            send("""{"type":"level","value":0.4}""")
            waitFor { server.level.value > 0f }
            assertEquals(0.4f, server.level.value)
            send("""{"type":"open","place":"approval"}""")
            waitFor { opened.size == 1 }
            send("""{"type":"open","place":"elsewhere"}""")
            waitFor { opened.size == 2 }
            askToOpen(File(dir, "overlay.json"), "chat") // `Clark.exe --chat` while the app runs
            waitFor { opened.size == 3 }
            assertEquals(listOf("approval", "as it is", "chat"), opened.toList())
        }
        waitFor { server.cards.value.isEmpty() }
        assertTrue(server.cards.value.isEmpty()) // the device went away: its cards go too
        waitFor { server.level.value == 0f }
        assertEquals(0f, server.level.value)
    }

    /**
     * The control notice comes from the process that takes control (`computer-use` on the Main Computer), beside the
     * device's own connection: the answer goes back to it alone, and only its card goes when it leaves.
     */
    @Test
    fun aNoticeOnItsOwnConnectionIsAnsweredThereAndGoesWithIt() {
        val dir = Files.createTempDirectory("overlay").toFile()
        val server = OverlayServer(onOpen = {}, file = File(dir, "overlay.json")).also { it.start() }
        val (port, token) = channel(dir)
        fun peer(): Triple<Socket, java.io.BufferedReader, (String) -> Unit> {
            val s = Socket(InetAddress.getLoopbackAddress(), port).also { it.soTimeout = 500 }
            val r = s.getInputStream().bufferedReader()
            val w = s.getOutputStream().bufferedWriter()
            val send = { line: String ->
                w.write(line)
                w.write("\n")
                w.flush()
            }
            send("""{"type":"hello","nonce":"${"ab".repeat(16)}"}""")
            val nonce = Json.parseToJsonElement(r.readLine()).jsonObject.getValue("nonce").jsonPrimitive.content
            send("""{"type":"auth","mac":"${mac(token, "device", nonce)}"}""")
            return Triple(s, r, send)
        }
        val (device, fromDevice, toDevice) = peer()
        toDevice("""{"type":"device"}""")
        fromDevice.readLine() // active
        toDevice("""{"type":"show","tag":"talk","nonce":"t1","kind":"pill"}""")
        val (control, fromControl, toControl) = peer()
        toControl("""{"type":"show","tag":"notice","nonce":"n1","kind":"notice","until":1}""")
        waitFor { server.cards.value.size == 2 }
        server.shown(server.cards.value.single { it.kind == "notice" })
        assertEquals("""{"type":"shown","tag":"notice","nonce":"n1"}""", fromControl.readLine())
        assertFailsWith<java.net.SocketTimeoutException> { fromDevice.readLine() } // nothing for the device
        toControl(
            "{\"type\":\"show\",\"tag\":\"announce\",\"nonce\":\"a1\",\"kind\":\"toast\",\"title\":\"x\",\"keep\":true}"
        )
        waitFor { server.cards.value.size == 3 }
        control.close()
        waitFor { server.cards.value.size == 2 }
        val kept = server.cards.value.single { it.tag == "announce" } // the supervisor's line outlives its connection
        server.drop(server.cards.value.single { it.tag == "talk" }) // the device's own card is the device's to hide
        server.drop(kept)
        assertEquals(listOf("talk"), server.cards.value.map { it.tag })
        server.press("talk", "end") // the device's connection goes on
        assertEquals("""{"type":"press","tag":"talk","button":"end"}""", fromDevice.readLine())
        device.close()
    }

    /** The 3 s warning's bar (board W-87) empties with the time left. */
    @Test
    fun theNoticeBarShrinksWhileTheSecondsRun() =
        runBlocking(Dispatchers.Main) {
            val came = System.currentTimeMillis()
            val card =
                Card("notice", "notice", Json.parseToJsonElement("""{"until":${came + 3000}}""").jsonObject, came)
            val scene =
                ImageComposeScene(398, 160, Density(1f), coroutineContext[ContinuationInterceptor]!!) {
                    NoticeCard(card, came)
                }
            val start = System.nanoTime()
            /** The widest run of light pixels in a row: the bar (no letter is near as wide; its track is dark). */
            suspend fun barAt(ms: Long): Int {
                var image = scene.render(System.nanoTime() - start)
                while (System.currentTimeMillis() < came + ms) {
                    delay(20)
                    image = scene.render(System.nanoTime() - start)
                }
                val pixels = Bitmap.makeFromImage(image)
                return (0 until 160).maxOf { y ->
                    var run = 0
                    (0 until 398).maxOf { x ->
                        run = if ((pixels.getColor(x, y) shr 16 and 0xFF) > 200) run + 1 else 0
                        run
                    }
                }
            }
            try {
                val widths = listOf(500L, 1500L, 2500L).map { barAt(it) }
                assertTrue(widths[0] > widths[1] && widths[1] > widths[2] && widths[2] > 0, "$widths")
                assertTrue(widths[1] in 140..200, "half of 364 px is left at half time: $widths")
            } finally {
                scene.close()
            }
        }

    @Test
    fun aPeerWithoutTheTokenIsClosedAndShowsNothing() {
        val dir = Files.createTempDirectory("overlay").toFile()
        val server = OverlayServer(onOpen = {}, file = File(dir, "overlay.json")).also { it.start() }
        val (port, _) = channel(dir)
        Socket(InetAddress.getLoopbackAddress(), port).use { s ->
            val r = s.getInputStream().bufferedReader()
            val w = s.getOutputStream().bufferedWriter()
            w.write("""{"type":"hello","nonce":"${"cd".repeat(16)}"}""" + "\n")
            w.flush()
            r.readLine() // the proof
            w.write("""{"type":"auth","mac":"wrong"}""" + "\n")
            w.write("""{"type":"show","tag":"t","nonce":"n","kind":"notice","until":1}""" + "\n")
            w.flush()
            assertNull(r.readLine()) // closed
        }
        assertTrue(server.cards.value.isEmpty())
    }

    @Test
    fun anAppThatIsEndingIsWaitedFor() {
        val dir = kotlin.io.path.createTempDirectory().toFile()
        val channel =
            java.nio.channels.FileChannel.open(
                java.io.File(dir, "ui.lock").toPath(),
                java.nio.file.StandardOpenOption.CREATE,
                java.nio.file.StandardOpenOption.WRITE,
            )
        val lock = channel.lock()
        kotlin.concurrent.thread {
            Thread.sleep(700)
            lock.release()
        }
        assertFalse(handOff(dir)) // its lock came free: this one is the app now
    }
}
