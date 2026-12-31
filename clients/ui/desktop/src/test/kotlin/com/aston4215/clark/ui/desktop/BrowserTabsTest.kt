package com.aston4215.clark.ui.desktop

import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import java.io.File
import java.net.InetAddress
import java.net.Socket
import java.nio.file.Files
import java.util.concurrent.CopyOnWriteArrayList
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** The Browser page's tabs without their pages; those need the owner's desktop: `BrowserWindowTest`. */
class BrowserTabsTest {
    private val dir = Files.createTempDirectory("report").toFile()

    private fun ask(line: String, onReport: (File, String?) -> String?) =
        OverlayServer({}, File(dir, "overlay.json"), onReport = onReport).start().let {
            val o = Json.parseToJsonElement(File(dir, "overlay.json").readText()).jsonObject
            val token = o.getValue("token").jsonPrimitive.content
            Socket(InetAddress.getLoopbackAddress(), o.getValue("port").jsonPrimitive.content.toInt()).use { s ->
                val r = s.getInputStream().bufferedReader()
                val w = s.getOutputStream().bufferedWriter()
                fun send(l: String) {
                    w.write(l)
                    w.write("\n")
                    w.flush()
                }
                send("""{"type":"hello","nonce":"${"ab".repeat(16)}"}""")
                val nonce = Json.parseToJsonElement(r.readLine()).jsonObject.getValue("nonce").jsonPrimitive.content
                send("""{"type":"auth","mac":"${mac(token, "device", nonce)}"}""")
                send(line)
                Json.parseToJsonElement(r.readLine()).jsonObject.getValue("problem")
            }
        }

    @Test
    fun aReportIsShownAndAnswered() {
        val shown = CopyOnWriteArrayList<Pair<File, String?>>()
        assertEquals(
            JsonNull,
            ask("""{"type":"report","path":"D:\\보고.html","by":"Mail"}""") { f, by ->
                shown += f to by
                null
            },
        )
        assertEquals(listOf(File("D:\\보고.html") to "Mail"), shown.toList())
        assertEquals("no", ask("""{"type":"report"}""") { _, _ -> "no" }.jsonPrimitive.content)
    }

    @Test
    fun onlyAnHtmlFileOfThisComputer() {
        val text = File(dir, "a.txt").apply { writeText("x") }
        for (f in listOf(text, File(dir, "none.html"), File("relative.html"), dir)) assertNotNull(
            BrowserTabs().report(f, null)
        )
    }

    @Test
    fun aPdfOpensInTheViewerAndInAPagesEmbedButNoScriptReadsIt() {
        val pdf = File(dir, "보고.pdf").apply { writeBytes("%PDF-1.4".toByteArray()) }
        File(dir, "r.html").writeText("<embed src=\"보고.pdf\">")
        assertEquals(null, BrowserTabs().report(pdf, "Mail"))
        val at = ReportServer.open(ReportServer.fileUrl(pdf))
        assert(at.startsWith("http://127.0.0.1:")) { at }
        fun get(url: String, dest: String): String =
            java.net.URI(url).let { u -> // by hand: HttpURLConnection drops Sec- headers
                Socket(InetAddress.getLoopbackAddress(), u.port).use { s ->
                    s.getOutputStream()
                        .write(
                            "GET ${u.rawPath} HTTP/1.1\r\nHost: ${u.host}:${u.port}\r\nSec-Fetch-Dest: $dest\r\nConnection: close\r\n\r\n"
                                .toByteArray()
                        )
                    val head = s.getInputStream().bufferedReader().lineSequence().takeWhile { it.isNotEmpty() }.toList()
                    head[0].split(' ')[1] +
                        (head
                            .firstOrNull { it.startsWith("Content-type:", true) }
                            ?.substringAfter(':')
                            ?.trim()
                            ?.let { " $it" } ?: "")
                }
            }
        for (dest in listOf("document", "embed", "object", "iframe")) assertEquals(
            "200 application/pdf",
            get(at, dest),
            dest,
        )
        assertEquals("403", get(at, "empty")) // a fetch
        val page = ReportServer.open(ReportServer.fileUrl(File(dir, "r.html")))
        assertEquals("403", get(page, "embed")) // an HTML page is never embedded
    }

    private fun BrowserTabs.titles() = state.value.tabs.map { it.title.ifEmpty { it.url.substringAfterLast('/') } }

    @Test
    fun aReportTakesTheEmptyTabAndComesBackToItsOwn() {
        val tabs = BrowserTabs()
        val a = File(dir, "a.html").apply { writeText("a") }
        val b = File(dir, "b.html").apply { writeText("b") }
        assertEquals(listOf(null, null, null), listOf(a, b, a).map { tabs.report(it, "Mail") })
        val s = tabs.state.value
        assertEquals(listOf("a.html", "b.html"), tabs.titles())
        assertEquals("a.html" to 3, s.tabs.first { it.id == s.current }.url.substringAfterLast('/') to s.front)
        s.tabs.forEach { tabs.close(it.id) }
        assertEquals(listOf(""), tabs.titles()) // closing the last leaves a new one, current
        assertEquals(tabs.state.value.tabs.single().id, tabs.state.value.current)
    }

    @Test
    fun anAgentsStepComesToTheFrontOnceAndItsTabsGoWithTheBrowser() {
        val tabs = BrowserTabs()
        fun list(vararg t: String) =
            tabs.agents.take(Json.parseToJsonElement("""{"type":"tabs","tabs":[${t.joinToString()}]}""").jsonObject)
        val quiet = """{"id":"agent-1","agent":"mail","title":"Inbox","url":"https://m.example/","step":null}"""
        val asks = quiet.replace("null", "\"Approve it.\"")
        list(quiet)
        assertEquals(
            "own-1" to 0,
            tabs.state.value.current to tabs.state.value.front,
        ) // an Agent at work takes nothing over
        list(asks)
        list(asks)
        assertEquals("agent-1" to 1, tabs.state.value.current to tabs.state.value.front)
        assertEquals("Approve it.", tabs.state.value.tabs.last().step)
        val told = CopyOnWriteArrayList<String>()
        val browser: (kotlinx.serialization.json.JsonObject) -> Unit = { told += it.toString() }
        tabs.agents.connected(browser)
        tabs.reload("agent-1")
        repeat(100) { if (told.isEmpty()) Thread.sleep(10) }
        assertEquals(listOf("""{"type":"act","tab":"agent-1","act":"reload"}"""), told.toList())
        tabs.agents.gone(browser)
        assertEquals("own-1" to 1, tabs.state.value.current to tabs.state.value.tabs.size)
    }

    @Test
    fun aSignInWaitsForItsAnswerAndNeverIsKept() {
        val store = com.aston4215.clark.ui.MemoryStore()
        val tabs = BrowserTabs(store)
        fun take(m: String) = tabs.agents.take(Json.parseToJsonElement(m).jsonObject)
        val signs = """{"type":"signin","tab":"agent-1","site":"m.example","user":null,"password":"s3cret"}"""
        take(signs)
        assertEquals(0, tabs.state.value.signIns.size) // no such tab
        take(
            """{"type":"tabs","tabs":[{"id":"agent-1","agent":"mail","title":"","url":"https://m.example/","step":null}]}"""
        )
        take(signs)
        assertEquals("s3cret", tabs.state.value.signIns.getValue("agent-1").password)
        assertEquals(false, "s3cret" in tabs.state.value.toString())
        tabs.answered("agent-1")
        take(signs)
        assertEquals(1, tabs.state.value.signIns.size) // Not now: asked again the next time
        tabs.answered("agent-1", never = true)
        take(signs)
        assertEquals(0, tabs.state.value.signIns.size)
        BrowserTabs(store).also {
            it.signedIn(it.state.value.current!!, "m.example", "me", "x")
            assertEquals(0, it.state.value.signIns.size)
        }
        take(signs.replace("m.example", "n.example"))
        take("""{"type":"tabs","tabs":[]}""")
        assertEquals(0, tabs.state.value.signIns.size) // gone with its tab
    }

    @Test
    fun koreanIsSentOnceItIsFinalAndShownWhileItIsNot() {
        val out = ArrayList<String>()
        val typed = Typed({ out += it }, { out += "($it)" })
        fun type(text: String, from: Int, to: Int) =
            typed.take(TextFieldValue(text, TextRange(text.length), if (from < to) TextRange(from, to) else null))
        type("ㅎ", 0, 1)
        type("한", 0, 1)
        type("한ㄱ", 1, 2)
        type("한글", 1, 2)
        assertEquals("", type("한글", 0, 0).text)
        type("a", 0, 0)
        assertEquals(listOf("(ㅎ)", "(한)", "한", "(ㄱ)", "(글)", "글", "a"), out)
    }

    @Test
    fun pressesNearEachOtherCount() {
        val one = Clicks().next(1000, 5f, 5f)
        assertEquals(
            listOf(1, 2, 1, 1),
            listOf(one, one.next(1200, 6f, 5f), one.next(1700, 5f, 5f), one.next(1100, 50f, 5f)).map { it.count },
        )
    }
}
