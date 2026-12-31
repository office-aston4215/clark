package com.aston4215.clark.ui.desktop

import androidx.compose.ui.awt.ComposeWindow
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.Token
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.WebTab
import java.awt.Color
import java.awt.Point
import java.awt.Robot
import java.awt.event.InputEvent
import java.awt.event.KeyEvent
import java.io.File
import java.nio.file.Files
import java.util.concurrent.CompletableFuture
import java.util.concurrent.TimeUnit
import javax.imageio.ImageIO
import javax.swing.SwingUtilities
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import org.junit.Assume.assumeTrue

/**
 * The Browser page in a real window, with WebView2 laid over it and the owner's mouse and keys: it takes the desktop
 * for some seconds, so only with CLARK_SCREEN_TESTS=1, as the Python `screen` tests.
 */
class BrowserWindowTest {
    private val robot = Robot()

    private fun until(what: String, seconds: Int = 20, ok: () -> Boolean) {
        repeat(seconds * 10) {
            if (ok()) return
            Thread.sleep(100)
        }
        ImageIO.write(robot.createScreenCapture(mainWindow!!.bounds), "png", File("build/browser-window-failed.png"))
        error("not within $seconds s: $what")
    }

    private fun pixel(x: Int, y: Int): Color =
        Point(x, y).also { SwingUtilities.convertPointToScreen(it, mainWindow) }.let { robot.getPixelColor(it.x, it.y) }

    private fun click(x: Int, y: Int) {
        Point(x, y).also { SwingUtilities.convertPointToScreen(it, mainWindow) }.let { robot.mouseMove(it.x, it.y) }
        robot.mousePress(InputEvent.BUTTON1_DOWN_MASK)
        robot.mouseRelease(InputEvent.BUTTON1_DOWN_MASK)
        robot.delay(400)
    }

    private fun type(text: String) = text.forEach {
        val k = KeyEvent.getExtendedKeyCodeForChar(it.code)
        robot.keyPress(k)
        robot.keyRelease(k)
        robot.delay(30)
    }

    private fun window(tabs: BrowserTabs) {
        val client =
            UiClient(
                    Fixtures(),
                    { Token("t", Long.MAX_VALUE / 4, "dev") },
                    CoroutineScope(SupervisorJob() + Dispatchers.Default),
                )
                .also { it.start() }
        SwingUtilities.invokeAndWait {
            mainWindow =
                ComposeWindow().apply {
                    setBounds(100, 60, 1440, 800)
                    isUndecorated = true
                    isAlwaysOnTop = true
                    setContent { App(client, wide = true, start = Page.Home, web = tabs) }
                    isVisible = true
                    toFront()
                }
        }
    }

    @Test
    fun aReportAndASiteInTheWindow() {
        assumeTrue("CLARK_SCREEN_TESTS is not 1", System.getenv("CLARK_SCREEN_TESTS") == "1")
        val dir = Files.createTempDirectory("report").toFile()
        File(dir, "side.svg").writeText("<svg xmlns='http://www.w3.org/2000/svg' width='40' height='40'/>")
        val from = java.util.concurrent.CopyOnWriteArrayList<String?>() // the Referer a map server gets
        val map =
            com.sun.net.httpserver.HttpServer.create(java.net.InetSocketAddress("127.0.0.1", 0), 0).apply {
                createContext("/") { x ->
                    from += x.requestHeaders.getFirst("Referer")
                    x.sendResponseHeaders(404, -1)
                    x.close()
                }
                start()
            }
        val page =
            File(dir, "지도 보고서.html").apply {
                writeText(
                    "<meta charset=utf-8><title>지도</title><body style='margin:0;background:#00ff00'><input id=i style='position:absolute;left:100px;top:100px;width:300px;height:60px'>" +
                        "<img id=t src='https://tile.openstreetmap.org/3/6/3.png' style='position:absolute;top:300px'>" +
                        "<img id=s src=side.svg><img src='http://localhost:${map.address.port}/tile'><script>window.read='';fetch('side.svg').then(r=>read=r.ok?'yes':'no',()=>read='no')</script>"
                )
            }
        val tabs = BrowserTabs()
        window(tabs)
        try {
            assertEquals(null, tabs.report(page, "Clark"))
            fun js(script: String): String =
                CompletableFuture<String>()
                    .also { f ->
                        tabs.onUi(tabs.state.value.current!!) { b ->
                            f.complete(runCatching { "${b?.evaluate("return String($script)")}" }.getOrElse { "$it" })
                        }
                    }
                    .get(10, TimeUnit.SECONDS)
            until("the report over the page") { pixel(800, 400) == Color.GREEN }
            until("a map tile from the web") { js("document.getElementById('t').naturalWidth") == "256" }
            until("the page's own picture") { js("document.getElementById('s').naturalWidth") == "40" }
            until("its script kept from the file") { js("window.read") == "no" }
            until("the Referer") { from.isNotEmpty() }
            assertTrue(from[0]!!.matches(Regex("http://127\\.0\\.0\\.1:\\d+/")), "$from") // where it is, not which file
            assertEquals(
                "지도" to page.name,
                tabs.state.value.tabs.single().let { it.title to com.aston4215.clark.ui.shownAddress(it.url) },
            )
            assertEquals("지도", tabs.state.value.tabs.single().title)
            click(60 + 200, 92 + 130)
            type("abc")
            until("typing in the page") { js("document.getElementById('i').value") == "abc" }
            ImageIO.write(robot.createScreenCapture(mainWindow!!.bounds), "png", File("build/browser-window.png"))

            click(30, 88) // Home: the page goes with it
            until("Home without the report over it") { pixel(800, 400) != Color.GREEN }
            click(30, 248) // Browser again: as it was left
            until("the report again") { pixel(800, 400) == Color.GREEN }
            assertEquals("abc", js("document.getElementById('i').value"))

            click(500, 68) // the address field takes the keyboard back from the page
            type("example.com\n")
            until("the site") {
                tabs.state.value.tabs.single().let {
                    it.url == "https://example.com/" && it.title == "Example Domain" && it.back && !it.report
                }
            }
            tabs.back(tabs.state.value.current!!)
            until("the report by Back") { pixel(800, 400) == Color.GREEN }

            tabs.agentTabs(
                listOf(WebTab("agent-1", "Sign in", "https://login.example/", agent = "mail", step = "Approve it."))
            )
            until("the Agent's tab in place of the page") { pixel(800, 400) != Color.GREEN }
            tabs.agentTabs(emptyList())
            until("the report after it") { pixel(800, 400) == Color.GREEN }
            tabs.close(tabs.state.value.current!!)
            until("an empty tab") { pixel(800, 400) != Color.GREEN && tabs.state.value.tabs.single().url.isEmpty() }
            assertTrue(mainWindow!!.isVisible)
        } finally {
            SwingUtilities.invokeAndWait {
                mainWindow!!.dispose()
                mainWindow = null
            }
        }
    }

    /** The owner signs in on a page of their own tab, with real keys: refused first, then let in. */
    @Test
    fun aSignInOfTheOwnersOwn() {
        assumeTrue("CLARK_SCREEN_TESTS is not 1", System.getenv("CLARK_SCREEN_TESTS") == "1")
        val form =
            "<!doctype html><title>%s</title><body style='margin:0;background:#00ff00'><form autocomplete=off action='%s'>" +
                "<input name=u style='position:absolute;left:100px;top:100px;width:300px;height:40px'><input name=p type=password style='position:absolute;left:100px;top:200px;width:300px;height:40px'><button hidden></button></form>"
        var tries = 0
        val site =
            com.sun.net.httpserver.HttpServer.create(java.net.InetSocketAddress("127.0.0.1", 0), 0).apply {
                createContext("/") { x ->
                    val html =
                        when (x.requestURI.path) {
                            "/" -> form.format("One", "/again")
                            "/again" -> form.format("Two", if (tries++ < 2) "/again" else "/in")
                            else -> "<title>In</title><body style='background:#00ff00'>"
                        }.toByteArray()
                    x.responseHeaders.add("Content-Type", "text/html")
                    x.sendResponseHeaders(200, html.size.toLong())
                    x.responseBody.write(html)
                    x.close()
                }
                start()
            }
        val tabs = BrowserTabs(insecure = true)
        val id = tabs.state.value.current!!
        tabs.go(id, "http://127.0.0.1:${site.address.port}/")
        window(tabs)
        try {
            tabs.report(
                File(Files.createTempDirectory("r").toFile(), "r.html").apply { writeText("r") },
                null,
            ) // the page comes to the front
            tabs.select(id)
            fun titled(t: String) = tabs.state.value.tabs.any { it.id == id && it.title == t }
            fun signIn(password: String) {
                until("the page") { pixel(800, 600) == Color.GREEN }
                click(60 + 200, 92 + 120)
                type("me")
                click(60 + 200, 92 + 220)
                type(password)
                type("\n")
            }
            until("the site") { titled("One") }
            repeat(3) { // the form again each time: no click or key is lost to the watching
                signIn("wrong$it")
                until("refused") {
                    titled("Two") && tabs.state.value.tabs.any { t -> t.url.endsWith("?u=me&p=wrong$it") }
                }
                Thread.sleep(1200)
                assertEquals(0, tabs.state.value.signIns.size)
            }
            signIn("right")
            until("the sign-in") { tabs.state.value.signIns.isNotEmpty() }
            assertEquals(
                Triple("127.0.0.1", "me", "right"),
                tabs.state.value.signIns.getValue(id).let { Triple(it.site, it.user, it.password) },
            )
        } finally {
            site.stop(0)
            SwingUtilities.invokeAndWait {
                mainWindow!!.dispose()
                mainWindow = null
            }
        }
    }

    /** Clark's own browser (core's, with its real Chrome and a throwaway profile) as the overlay channel's peer. */
    @Test
    fun anAgentsTabIsSeenAndUsed() {
        assumeTrue("CLARK_SCREEN_TESTS is not 1", System.getenv("CLARK_SCREEN_TESTS") == "1")
        val repo = generateSequence(File("").absoluteFile) { it.parentFile }.first { File(it, "uv.lock").isFile }
        val dir = Files.createTempDirectory("live").toFile()
        val tabs = BrowserTabs()
        OverlayServer({}, File(dir, "overlay.json"), agents = tabs.agents).start()
        window(tabs)
        val script =
            File(dir, "live.py").apply {
                writeText(
                    """
import asyncio, sys
from pathlib import Path
from clark.browser.engine import Engine
from clark.browser.live import Live
from clark.device.overlay import connect, trusted
PAGE = "data:text/html,<title>Sign in</title><body style='margin:0;background:rgb(0,255,0)'><input id=i style='position:absolute;left:100px;top:100px;width:400px;height:80px' oninput='document.title=this.value'><script>addEventListener('keydown',e=>{if(e.key=='Enter')location='about:blank'})</script>"
async def main():
    folder = Path(sys.argv[1])
    engine = Engine(folder / "profile")
    live = asyncio.create_task(Live(engine, lambda: connect(folder / "overlay.json", trusted)).run())
    await engine.run("mail", "tabs", {})
    page = await engine._new_tab(engine.tabs["mail"])
    await page.goto(PAGE)
    await engine._new_tab(engine.tabs["mail"])  # another in front of it in the same window
    engine.tabs["mail"].current = page
    print((await engine.run("mail", "owner", {"minutes": 1, "step": "Type abc and Enter."})).text, flush=True)
    await asyncio.sleep(1)
    await engine.close()
asyncio.run(main())
"""
                )
            }
        val python =
            ProcessBuilder(File(repo, ".venv/Scripts/python.exe").path, script.path, dir.path)
                .redirectErrorStream(true)
                .start()
        try {
            until("the step's tab in front, live") {
                tabs.state.value.let { s -> s.tabs.firstOrNull { it.id == s.current }?.step != null } &&
                    pixel(800, 500).let { it.green > 240 && it.red < 30 }
            }
            val scale = 1000 / 1280.0 // the page's place is 1000 wide in this window
            click((60 + 300 * scale).toInt(), (132 + 140 * scale).toInt())
            type("abc")
            until("what was typed") { tabs.state.value.tabs.any { it.title == "abc" } }
            ImageIO.write(robot.createScreenCapture(mainWindow!!.bounds), "png", File("build/browser-live.png"))
            type("\n")
            until("the step's end") { tabs.state.value.tabs.none { it.step != null } }
            val said = python.inputStream.bufferedReader().readText()
            assertTrue("The page moved on" in said, said)
            until("no tabs of a browser that ended") { tabs.state.value.tabs.none { it.agent != null } }
        } finally {
            python.destroy()
            SwingUtilities.invokeAndWait {
                mainWindow!!.dispose()
                mainWindow = null
            }
        }
    }
}
