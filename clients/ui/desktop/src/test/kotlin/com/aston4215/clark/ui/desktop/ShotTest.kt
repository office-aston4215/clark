package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.text.input.TextFieldValue
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.ChatState
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.Loaded
import com.aston4215.clark.ui.MemoryStore
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.StopSwitch
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/** Runs only with CLARK_SHOTS set (it takes a while): `gradlew :ui-desktop:test --tests *ShotTest*`. */
class ShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null

    @Test
    fun pages() {
        assumeTrue("CLARK_SHOTS is not set", on)
        for (p in Page.entries) shot("win-${p.name.lowercase()}", 1440, 900) { App(it, wide = true, start = p) }
        // then the drawer over it
        shot(
            "phone-chat",
            390,
            844,
            use = { scene, settle ->
                for (type in listOf(PointerEventType.Press, PointerEventType.Release)) scene.sendPointerEvent(
                    type,
                    Offset(24f, 30f),
                )
                settle(null) // it slides in
                settle("phone-drawer")
            },
        ) {
            App(it, wide = false)
        }
        for (p in Page.entries) shot("phone-${p.name.lowercase()}", 390, 844) { App(it, wide = false, start = p) }
        val stop =
            Fixtures(
                edit = { name, text ->
                    if (name == "feed" || name == "status")
                        text
                            .replace(
                                "\"emergency_stop\": false",
                                "\"emergency_stop\": true, \"stop_since\": \"2026-12-20T05:22:00Z\"",
                            )
                            .replace("\"state\": \"up\"", "\"state\": \"stopped\"")
                    else text
                }
            )
        // one process down
        val beats =
            Fixtures(
                edit = { name, text ->
                    if (name == "status")
                        text.replace(
                            "\"processes\": [",
                            "\"processes\": [{\"name\": \"wsl:clark-db\", \"at\": \"2026-12-20T08:51:38Z\", \"up\": true}, " +
                                "{\"name\": \"device\", \"at\": \"2026-12-20T08:49:00Z\", \"up\": false}, ",
                        )
                    else text
                }
            )
        shot("win-home-beats", 1440, 900, fixtures = beats) { App(it, wide = true) }
        // E-62: a new installation
        val fresh =
            Fixtures(
                edit = { name, text ->
                    if (name == "home")
                        text.replaceFirst(
                            "{",
                            """{"setup": [{"id": "installed", "done": true}, {"id": "model", "done": true},
                            {"id": "google", "done": false}, {"id": "phone", "done": false}, {"id": "message", "done": false}],""",
                        )
                    else text
                }
            )
        for ((where, w, h) in listOf(Triple("win", 1440, 900), Triple("phone", 390, 844))) {
            val wide = where == "win"
            shot("$where-home-setup", w, h, fixtures = fresh) { App(it, wide = wide, start = Page.Home) }
        }
        shot("win-home-setup-low", 1280, 700, fixtures = fresh) { App(it, wide = true) }
        // The Usage card in dollars, as a run that left it there opens (no click: the kept unit is read at start).
        val dollars = MemoryStore().apply { write("usage_unit", "usd") }
        shot("win-home-dollars", 1440, 900, settleMs = 4000) { App(it, wide = true, store = dollars) }
        shot("win-estop", 1440, 900, fixtures = stop) { App(it, wide = true) }
        shot("win-disconnected", 1440, 900, settleMs = 2200, fixtures = Fixtures(closeAfter = 1500L to 1006)) {
            App(it, wide = true)
        }
        shot("win-update", 1440, 900, fixtures = Fixtures(closeAfter = 1500L to 4426)) { App(it, wide = true) }
        shot("phone-estop", 390, 844, fixtures = stop) { App(it, wide = false) }
        for ((where, w, h) in listOf(Triple("win", 1440, 900), Triple("phone", 390, 844))) shot(
            "$where-stopping",
            w,
            h,
            settleMs = 2200,
            fixtures = Fixtures(closeAfter = 1500L to 1006, answers = false),
        ) { client ->
            val stop = remember {
                StopSwitch(client, MemoryStore().apply { write("stop", """{"on":true,"at":"2026-12-20T05:22:00Z"}""") })
            }
            App(client, wide = where == "win", stop = stop)
        }
        for (p in Page.entries) shot(
            "win-old-${p.name.lowercase()}",
            1440,
            900,
            settleMs = 2200,
            fixtures = Fixtures(closeAfter = 1500L to 1006),
        ) {
            App(it, wide = true, start = p)
        }
        shot("phone-old-home", 390, 844, settleMs = 2200, fixtures = Fixtures(closeAfter = 1500L to 1006)) {
            App(it, wide = false, start = Page.Home)
        }
        shot("phone-old-chat", 390, 844, settleMs = 2200, fixtures = Fixtures(closeAfter = 1500L to 1006)) {
            App(it, wide = false)
        }
        // board StatesWin: a view that never loaded, and no connection before any data
        val failing = Fixtures(edit = { _, _ -> """{}, "error": "db_unavailable: the database is not answering"""" })
        shot("state-error", 320, 340, fixtures = failing) {
            val home by remember { it.watch("home") }.collectAsState()
            ClarkTheme { Loaded(home, it, "home", what = "Usage") {} }
        }
        shot("state-disconnected", 320, 340, fixtures = Fixtures(closeAfter = 300L to 1006)) {
            ClarkTheme { Loaded(null, it, "home") {} }
        }
    }

    /**
     * The composer with a line and with more lines than it shows: the words start where the hint did, the button stays
     * round.
     */
    @Test
    fun composer() {
        assumeTrue("CLARK_SHOTS is not set", on)
        for ((where, w) in listOf("win" to 1440, "phone" to 390)) {
            for ((name, words) in
                listOf("hint" to "", "typed" to "안녕 Clark", "long" to (1..8).joinToString("\n") { "줄 $it" })) shot(
                "$where-composer-$name",
                w,
                500,
                settleMs = 1500,
            ) {
                App(it, wide = where == "win")
                LaunchedEffect(Unit) { ChatState.of(it).draft = TextFieldValue(words) }
            }
        }
    }

    /** Scrolled up in a low window: the rows fade above the composer, the jump button is at the right. */
    @Test
    fun chatScrolled() {
        assumeTrue("CLARK_SHOTS is not set", on)
        val feed = javaClass.getResource("/shots/feed-markdown.json")!!.readText()
        for ((where, w) in listOf("win" to 1440, "phone" to 390)) shot(
            "$where-chat-newest",
            w,
            500,
            settleMs = 1500,
            fixtures = Fixtures(edit = { name, text -> if (name == "feed") feed else text }),
            use = { scene, settle ->
                scene.sendPointerEvent(PointerEventType.Scroll, Offset(w - 190f, 200f), scrollDelta = Offset(0f, -2f))
                settle("$where-chat-scrolled")
            },
        ) {
            App(it, wide = where == "win")
        }
    }

    @Test
    fun chat() {
        assumeTrue("CLARK_SHOTS is not set", on)
        val shots = javaClass.getResource("/shots/feed-voice.json")!!.path.substringBeforeLast('/')
        fun feedFrom(file: String) =
            Fixtures(
                edit = { name, text ->
                    when (name) {
                        "feed" -> java.io.File(shots, file).readText()
                        "status" ->
                            text.replaceFirst(
                                "{",
                                """{"core_errors": ["Gmail 503 on work@acme.com", "a stalled Mail task"], """,
                            )
                        else -> text
                    }
                }
            )
        shot("win-chat-voice", 1440, 900, fixtures = feedFrom("feed-voice.json")) { App(it, wide = true) }
        // the talk and call cards open, a refused message, the empty chat, Markdown
        for ((where, w, h) in listOf(Triple("win", 1440, 900), Triple("phone", 390, 844))) {
            val wide = where == "win"
            shot("$where-chat-unfolded", w, h, fixtures = feedFrom("feed-voice.json")) {
                ChatState.of(it).unfolded.putAll(mapOf("talk:t1" to true, "call:c2" to true))
                App(it, wide = wide)
            }
            // one critical report already read (folded), one that still sounds (unfolded)
            shot("$where-chat-critical", w, h, fixtures = feedFrom("feed-critical.json")) { App(it, wide = wide) }
            shot("$where-chat-empty", w, h, fixtures = feedFrom("feed-empty.json")) { App(it, wide = wide) }
            shot("$where-chat-markdown", w, h, fixtures = feedFrom("feed-markdown.json")) { App(it, wide = wide) }
            shot("$where-chat-refused", w, h, fixtures = Fixtures(refuses = "chat.send")) {
                App(it, wide = wide)
                LaunchedEffect(Unit) { ChatState.of(it).send("이 메시지는 거절됩니다") }
            }
        }
        shot("win-chat-folded", 1000, 700) { App(it, wide = true) }
        val file =
            java.io.File.createTempFile("clark-ui", ".json").apply {
                delete()
                deleteOnExit()
            }
        val store = DesktopUiStore(file).apply { write("chat_open", "true") }
        shot("win-chat-panel", 1000, 700) { App(it, wide = true, store = store) }
        // the owner's newest message has no answer yet; the open talk folded
        val ask = { name: String, text: String ->
            if (name == "feed")
                text
                    .replace("2026-12-20T05:0", "2026-12-20T04:0")
                    .replace("\"answering\": false", "\"answering\": true")
                    .replace(
                        """{"items": [""",
                        """{"items": [{"kind": "message", "id": "now", "at": "${java.time.Instant.now()}", "from": "owner", "label": "conversation", "body": "지금 상태 알려줘"},""",
                    )
            else text
        }
        val asked = Fixtures(edit = ask)
        shot("win-chat-thinking", 1440, 900, fixtures = asked) { App(it, wide = true) }
        shot("phone-chat-thinking", 390, 844, fixtures = asked) { App(it, wide = false) }
        val searching =
            Fixtures(
                edit = { name, text ->
                    ask(name, text).replace("\"answering\": true", "\"answering\": true, \"tool\": \"web_search\"")
                }
            )
        for ((where, w, h) in listOf(Triple("win", 1440, 900), Triple("phone", 390, 844))) shot(
            "$where-chat-searching",
            w,
            h,
            fixtures = searching,
        ) {
            App(it, wide = where == "win")
        }
        shot("win-chat-error", 1440, 900, fixtures = feedFrom("feed-error.json")) { App(it, wide = true) }
    }
}
