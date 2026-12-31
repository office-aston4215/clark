package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.ConnectionsScreen
import com.aston4215.clark.ui.DeviceTab
import com.aston4215.clark.ui.DevicesScreen
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.Shell
import com.aston4215.clark.ui.UiClient
import java.time.LocalDate
import kotlin.test.Test
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assume.assumeTrue

/**
 * The Devices and Connections pages and their sub-screens, beside boards W-40b, A-40b, W-50a, A-50a (CLARK_SHOTS set).
 */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class DevicesShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null

    /** A sub-screen as the shell shows it: the page's width on Windows (1440 less rail and chat), or the phone. */
    @Composable
    private fun Framed(client: UiClient, wide: Boolean, content: @Composable () -> Unit) = ClarkTheme {
        val shell = Shell(client, client.watch("status"), wide, {}, emptyList(), { true })
        val menu: (@Composable () -> Unit)? = if (wide) null else ({ IconBtn(I.menu, "Open menu", {}) })
        CompositionLocalProvider(LocalShell provides shell, LocalMenuButton provides menu) {
            Box(Modifier.fillMaxSize().background(C.bg)) { content() }
        }
    }

    @Test
    fun devices() {
        assumeTrue("CLARK_SHOTS is not set", on)
        fun win(
            name: String,
            w: Int = 1440,
            h: Int = 852,
            f: Fixtures = fixtures(),
            content: @Composable (UiClient) -> Unit,
        ) = shot("$name-win", w, h, 1500, f) { c -> Framed(c, true) { content(c) } }
        shot("dev-app-win", 1440, 852, fixtures = fixtures()) { App(it, wide = true, start = Page.Devices) }
        shot("dev-app-phone", 384, 832, fixtures = fixtures()) { App(it, wide = false, start = Page.Devices) }
        win("dev", 1000) { DevicesScreen(it) }
        win("dev-phone", 1000) { DevicesScreen(it, device = "d2") }
        win("dev-offline", 1000) { DevicesScreen(it, device = "d3") }
        win("dev-places", 1000) { DevicesScreen(it, tab = DeviceTab.Places, edit = "Gym") }
        win("dev-place-new", 1000) { DevicesScreen(it, tab = DeviceTab.Places, edit = "") }
        win("dev-cred", 1000) { DevicesScreen(it, tab = DeviceTab.Credentials, edit = "coupang") }
        win("dev-cred-new", 1000) { DevicesScreen(it, tab = DeviceTab.Credentials, edit = "") }
        win("dev-creds", 1000) { DevicesScreen(it, tab = DeviceTab.Credentials) }
        win("dev-recipes", 1000) { DevicesScreen(it, tab = DeviceTab.Recipes) }
        win("dev-all", 1000) { DevicesScreen(it, tab = DeviceTab.Sessions) }
        win("dev-narrow", 700, 700) { DevicesScreen(it) }
        win("dev-tall", 1200, 1100) { DevicesScreen(it) }
        win("dev-five", 1000, f = fixtures(::five)) { DevicesScreen(it) }
        win(
            "dev-none",
            1000,
            f =
                fixtures {
                    it.replace(Regex("\"devices\": \\[.*?\\],\n", RegexOption.DOT_MATCHES_ALL), "\"devices\": [],\n")
                },
        ) {
            DevicesScreen(it)
        }
        win("dev-stale", 1000, f = Fixtures(closeAfter = 700L to 1006)) { DevicesScreen(it) }
        fun phone(name: String, content: @Composable (UiClient) -> Unit) =
            shot("$name-phone", 384, 832, 1500, fixtures()) { c -> Framed(c, false) { content(c) } }
        phone("dev") { DevicesScreen(it) }
        phone("dev-offline") { DevicesScreen(it, device = "d3") }
        phone("dev-places") { DevicesScreen(it, tab = DeviceTab.Places, edit = "Pangyo office") }
        phone("dev-cred") { DevicesScreen(it, tab = DeviceTab.Credentials, edit = "") }
        phone("dev-place-new") { DevicesScreen(it, tab = DeviceTab.Places, edit = "") }
        phone("dev-creds") { DevicesScreen(it, tab = DeviceTab.Credentials) }
        phone("dev-cred-edit") { DevicesScreen(it, tab = DeviceTab.Credentials, edit = "coupang") }
        phone("dev-recipes") { DevicesScreen(it, tab = DeviceTab.Recipes) }
        phone("dev-all") { DevicesScreen(it, tab = DeviceTab.Sessions) }
        shot("dev-long-phone", 384, 1500, 1500, fixtures()) { c -> Framed(c, false) { DevicesScreen(c) } }
    }

    /** "Add device" (board E-44), opened with its button; the code stays live, or is used. */
    @Test
    fun addDevice() {
        assumeTrue("CLARK_SHOTS is not set", on)
        fun live() = fixtures().also { it.holds += "pairing.wait" }
        for ((size, wide) in listOf((1000 to 852) to true, (384 to 832) to false)) {
            val end = if (wide) "win" else "phone"
            fun open(name: String, f: Fixtures, pick: String?) =
                shot(
                    "add-device-$name-$end",
                    size.first,
                    size.second,
                    1500,
                    f,
                    { scene, settle ->
                        scene.press("Add device")
                        settle(null)
                        if (pick != null) scene.press(pick)
                        settle("add-device-$name-$end")
                    },
                ) { c ->
                    Framed(c, wide) { DevicesScreen(c) }
                }
            open("phone", live(), null)
            open("computer", live(), "Computer")
            open("watch", live(), "Watch")
            open("used", fixtures(), null)
            // a Main PC found by its address, not by a typed code
            val far = fixtures { it.replace("clark.aston4215.com", "clark.example.com/abcdefghij") }
            far.holds += "pairing.wait"
            open("address", far, "Computer")
        }
    }

    /**
     * The watch beside the others: worn, charging off the wrist, used by Clark; and the question before health data
     * goes.
     */
    @Test
    fun watch() {
        assumeTrue("CLARK_SHOTS is not set", on)
        val worn = fixturesOf(::withWatch)
        val off = fixturesOf { text, of ->
            withWatch(text, of)
                .replace("\"worn\": true", "\"worn\": false")
                .replace("\"battery\": 71", "\"battery\": 46")
                .replace(
                    "\"screen\": \"on\", \"session\": null, \"last\": {\"goal\": \"Start",
                    "\"screen\": \"off\", \"session\": null, \"last\": {\"goal\": \"Start",
                )
        }
        val used = fixturesOf { text, of ->
            withWatch(text, of)
                .replace(
                    "\"session\": null, \"last\": {\"goal\": \"Start",
                    """"session": {"id": "s0", "agent": "Clark", "goal": "Open the stretch timer", "started_at": "2026-12-20T05:02:00Z"}, "last": {"goal": "Start""",
                )
                .replace(
                    "\"sessions\": [",
                    """"sessions": [{"id": "s-run", "started_at": "2026-12-20T05:02:00Z", "ended_at": null, "goal": "Open the stretch timer", "task": null, "device": "w1", "agent": "Clark", "outcome": null},""",
                )
                .replace("\"week\": 2}", "\"week\": 3}")
                .replace("\"week\": 11}", "\"week\": 12}")
        }
        for ((state, f) in listOf("worn" to worn, "charging" to off, "used" to used)) {
            shot(
                "watch-$state-win",
                1000,
                852,
                1500,
                f,
                { scene, settle ->
                    if (state != "worn") return@shot
                    scene.click(872f, 727f)
                    settle(null)
                    settle("watch-delete-win")
                },
            ) { c ->
                Framed(c, true) { DevicesScreen(c, device = "w1") }
            }
            shot(
                "watch-$state-phone-start",
                384,
                1500,
                1500,
                f,
                { scene, settle ->
                    scene.sendPointerEvent(
                        PointerEventType.Scroll,
                        Offset(100f, 100f),
                        scrollDelta = Offset(9f, 0f),
                    ) // the watch is the fourth
                    settle("watch-$state-phone")
                    if (state == "worn") {
                        scene.click(268f, 970f)
                        settle(null)
                        settle("watch-delete-phone")
                    }
                },
            ) { c ->
                Framed(c, false) { DevicesScreen(c, device = "w1") }
            }
        }
        shot("watch-wide-win", 1500, 900, 1500, used) { c -> Framed(c, true) { DevicesScreen(c, device = "w1") } }
        shot(
            "watch-narrow-win",
            700,
            700,
            1500,
            used,
            { scene, settle ->
                scene.sendPointerEvent(PointerEventType.Scroll, Offset(300f, 200f), scrollDelta = Offset(9f, 0f))
                settle("watch-narrow-win")
            },
        ) { c ->
            Framed(c, true) { DevicesScreen(c, device = "w1") }
        }
        shot(
            "watch-app-start",
            1440,
            852,
            fixtures = worn,
            use = { scene, settle ->
                scene.click(968f, 250f)
                settle(null)
                settle("watch-app-win")
            },
        ) {
            App(it, wide = true, start = Page.Devices)
        }
        // the phone and the watch removed: their numbers stay, so any device has the button
        val alone = fixtures { text -> text.replace(Regex("\\{\"id\": \"d2\"[^\n]*\n"), "") }
        shot("health-no-carried-win", 1000, 852, 1500, alone) { c -> Framed(c, true) { DevicesScreen(c) } }
        val home =
            Fixtures(
                edit = { name, text ->
                    if (name != "home") text
                    else
                        text.replaceFirst(
                            "\"devices\": [",
                            """"devices": [{"id": "w1", "name": "Galaxy Watch8", "platform": "wear", "line": "Online · 71%", "dot": "ok"},""",
                        )
                }
            )
        shot("watch-home-win", 1440, 900, fixtures = home) { App(it, wide = true, start = Page.Home) }
    }

    /** Clicks what says [text], or is described by it: the last one drawn. */
    private fun ImageComposeScene.press(text: String) {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        val at =
            semanticsOwners
                .flatMap { all(it.unmergedRootSemanticsNode) }
                .last { n ->
                    n.config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true ||
                        n.config.getOrNull(SemanticsProperties.ContentDescription)?.contains(text) == true
                }
                .boundsInWindow
                .center
        click(at.x, at.y)
    }

    private fun ImageComposeScene.click(x: Float, y: Float) {
        for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) sendPointerEvent(
            t,
            Offset(x, y),
        )
    }

    /**
     * [text] with the watch and its two ended sessions, which "Sessions" counts too; asked for the watch's own, only
     * those.
     */
    private fun withWatch(text: String, of: String? = null): String {
        val ended =
            """{"id": "w-s1", "started_at": "2026-12-20T03:10:00Z", "ended_at": "2026-12-20T03:11:00Z", "goal": "Start a walk workout", "task": null, "device": "w1", "agent": "Clark", "outcome": "done"},
            {"id": "w-s2", "started_at": "2026-12-19T22:05:00Z", "ended_at": "2026-12-19T22:06:00Z", "goal": "Set a 10 minute timer", "task": null, "device": "w1", "agent": "Clark", "outcome": "done"}"""
        if (of == "w1") return """{"sessions": [$ended], "total": 2, "week": 2}"""
        if (text.trimStart().startsWith("{\"sessions\""))
            return text.replace("\"sessions\": [", "\"sessions\": [$ended,").replace("\"week\": 9}", "\"week\": 11}")
        return text.replace(
            "\"agents\": [\"Files\", \"Research\"]}],",
            """"agents": ["Files", "Research"]},
            {"id": "w1", "name": "Galaxy Watch8", "platform": "wear", "connected": true, "state": [], "owner_until": null, "fcm": true, "control": true, "battery": 71, "network": "wifi", "place": "Home", "paired_at": "2026-12-20T00:30:00Z", "seen_at": "2026-12-20T05:04:00Z", "worn": true, "capabilities": ["voice", "control", "notifications", "location", "health"], "front": null, "input_at": null, "screen": "on", "session": null, "last": {"goal": "Start a walk workout", "outcome": "done", "ended_at": "2026-12-20T03:11:00Z"}, "agents": ["Clark"]}],""",
        )
    }

    /** The fixtures as if their day, 2026-12-20, were today: "this week" must not run out. */
    private fun fixtures(more: (String) -> String = { it }) = fixturesOf { text, _ -> more(text) }

    /** The second argument of [more]: the device whose sessions are asked for. */
    private fun fixturesOf(more: (String, String?) -> String): Fixtures {
        lateinit var out: Fixtures
        out =
            Fixtures(
                edit = { name, text ->
                    val of =
                        if (name == "calls/device.sessions")
                            (out.calls.last { it["op"]?.jsonPrimitive?.content == "device.sessions" }["args"]
                                    as JsonObject)["device"]
                                ?.jsonPrimitive
                                ?.content
                        else null
                    if ("device" !in name && "pairing" !in name) text
                    else
                        (18..20).fold(more(text, of)) { t, day ->
                            t.replace("2026-12-$day", LocalDate.now().minusDays(20L - day).toString())
                        }
                }
            )
        return out
    }

    /** Two devices more than the stage has room for. */
    private fun five(text: String) =
        text.replace(
            "\"devices\": [",
            "\"devices\": [" +
                listOf("Old laptop" to 50, "Studio PC" to null).withIndex().joinToString("") { (i, d) ->
                    """{"id": "x$i", "name": "${d.first}", "platform": "windows", "connected": true, "state": [], "battery": ${d.second}, "screen": "on", "session": null, "last": null, "agents": [], "capabilities": []},"""
                },
        )

    private fun answer(test: String) = Fixtures(edit = { name, text -> if (name == "calls/mcp.test") test else text })

    @Test
    fun connections() {
        assumeTrue("CLARK_SHOTS is not set", on)
        shot("con-win", 1440, 900) { App(it, wide = true, start = Page.Connections) }
        shot("con-phone", 390, 844) { App(it, wide = false, start = Page.Connections) }
        for (open in
            listOf(
                "tracker",
                "github",
                "dooray",
                "work@acme.com",
                "me@gmail.com",
                "filesystem",
                "notion",
                "+",
                "+other",
            )) for (wide in listOf(true, false)) shot(
            "con-${open.substringBefore('@').replace("+", "add")}-${if (wide) "win" else "phone"}",
            if (wide) 948 else 384,
            if (wide) 852 else 832,
            1500,
        ) {
            Framed(it, wide) { ConnectionsScreen(it, open) }
        }
        val long =
            "A line that is long enough to wrap in the box on both of the screens, so that its end + Name: looks_like_another_line"
        val pins =
            answer(
                """{"at": "2026-12-20T05:02:00Z", "tools": [
            {"name": "old_pin", "state": "changed", "hash": "h1", "changed": ["description"], "now": "Says it.\n$long", "was": "Says it.",
             "definition": ["Name: old_pin", "Description: Says it.", "Description: $long", "Inputs also: {}"]},
            {"name": "not_shown", "state": "changed", "hash": "h2", "changed": ["hints"], "now": "", "was": null, "definition": ["Name: not_shown"]},
            {"name": "new\u200b", "state": "new", "hash": "h3", "changed": [], "now": "$long\n$long", "was": null, "definition": ["Name: new\\u{200b}", "Description: $long", "Description: $long",
             "Input \"path\", required: {\"description\": \"$long\", \"type\": \"string\"}", "Inputs also: {\"required\": [\"path\"], \"type\": \"object\"}", "Hints: {\"readOnlyHint\": true}"]},
            {"name": "imitates", "state": "new", "hash": "h4", "changed": [], "now": "Reads.\nHints: {}", "was": null, "definition": ["Name: imitates", "Description: Reads.", "Description: Hints: {}", "Inputs also: {}"]},
            {"name": "silent", "state": "new", "hash": "h5", "changed": [], "now": "", "was": null, "definition": ["Name: silent", "Inputs also: {}"]},
            {"name": "new_not_shown", "state": "new", "hash": "h6", "changed": [], "now": "Not shown.", "was": null}]}"""
            )
        val signIn = answer("""{"sign_in": "https://x.example"}""")
        for (wide in listOf(true, false)) {
            val where = if (wide) "win" else "phone"
            val (w, h) = if (wide) 948 to 852 else 384 to 832
            shot("con-pins-$where", w, h + 800, 1500, pins) { Framed(it, wide) { ConnectionsScreen(it, "tracker") } }
            shot("con-signin-$where", w, h, 1500, signIn) { Framed(it, wide) { ConnectionsScreen(it, "tracker") } }
            shot("con-failed-$where", w, h, 1500, Fixtures(refuses = "mcp.test")) {
                Framed(it, wide) { ConnectionsScreen(it, "filesystem") }
            }
            shot("con-stale-$where", w, h, 1500, Fixtures(closeAfter = 700L to 1006)) {
                Framed(it, wide) { ConnectionsScreen(it, "tracker") }
            }
        }
        shot("con-stale-list-phone", 384, 832, 1500, Fixtures(closeAfter = 700L to 1006)) {
            Framed(it, false) { ConnectionsScreen(it) }
        }
    }
}
