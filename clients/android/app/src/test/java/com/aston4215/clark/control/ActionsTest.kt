package com.aston4215.clark.control

import com.aston4215.clark.Act
import com.aston4215.clark.ActResult
import com.aston4215.clark.Action
import com.aston4215.clark.BinaryFrame
import com.aston4215.clark.ControlEnd
import com.aston4215.clark.ControlEnded
import com.aston4215.clark.ControlReady
import com.aston4215.clark.ControlStart
import com.aston4215.clark.Expect
import com.aston4215.clark.Node
import com.aston4215.clark.Observation
import com.aston4215.clark.Observe
import com.aston4215.clark.Typed
import com.aston4215.clark.wire
import java.io.File
import java.util.concurrent.CountDownLatch
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.fail
import org.junit.Test

private val FIELD =
    Node(1, 0, "edit", "Password", null, listOf("password"), listOf(0, 100, 200, 140), "pw", listOf("set_text"))
private val LIST = Node(2, 0, "list", "Inbox", null, listOf(), listOf(0, 200, 400, 600), null, listOf("scroll"))
private val ROOT = Node(0, null, "group", "Sign in", null, listOf(), listOf(0, 0, 400, 800), null, listOf("click"))

/** Records every call; node actions answer `nodeOk`. */
internal class FakePhone(
    var app: String = "com.android.chrome",
    var host: String? = "a.com",
    val nodeOk: Boolean = true,
    var nodes: List<Node> = listOf(ROOT, FIELD, LIST),
) : Phone {
    val calls: MutableList<String> = java.util.Collections.synchronizedList(mutableListOf())
    var shot: Shot? = null
    /** Whether the live input-focused field is a password field; null: the field is as read (no move). */
    var livePassword: Boolean? = null
    /** A tap whose gesture the system never answers: it waits until the session's end interrupts it. */
    var hang = false

    override fun read() = Observation(app, host, nodes, false, 1080, 2340, 0)

    override fun app() = app

    override fun address() = host

    override fun inApp(i: Int) = true

    /** Where Clark's own app is: null nowhere, else asked with the target and the points. */
    var clarks: (Int?, List<Pair<Int, Int>>) -> Boolean = { _, _ -> false }

    override fun own(i: Int?, points: List<Pair<Int, Int>>) = clarks(i, points)

    override fun node(i: Int, op: String, text: String?) = nodeOk.also { calls += "node $i $op" }

    override fun tap(x: Int, y: Int, times: Int): Boolean {
        calls += "tap $x $y $times"
        if (hang) CountDownLatch(1).await()
        return true
    }

    override fun longPress(x: Int, y: Int, ms: Int) = true.also { calls += "long $x $y $ms" }

    override fun openLink(url: String) = true.also { calls += "link $url" }

    override fun swipe(x: Int, y: Int, x2: Int, y2: Int) = true.also { calls += "swipe $x $y $x2 $y2" }

    override fun global(name: String) = true.also { calls += "global $name" }

    override fun enter() = true.also { calls += "enter" }

    override fun input(text: String, replace: Boolean, app: String?, part: String?): Boolean {
        val live = livePassword
        if (part != null && live != null && live != (part == "password")) throw FieldRefused(part)
        calls += "input $replace $app"
        return true
    }

    override fun openApp(name: String) = true.also { calls += "open $name" }

    override fun sleep(ms: Long) {
        calls += "sleep $ms"
    }

    override fun screenshot() = shot
}

private fun obs(phone: FakePhone) = phone.read()

class ActionsTest {
    /** Its Approve buttons and settings are the owner's: only what leaves it runs. */
    @Test
    fun clarksOwnAppIsNeverOperated() {
        fun run(a: Action, clarks: (Int?, List<Pair<Int, Int>>) -> Boolean) =
            FakePhone().let {
                it.clarks = clarks
                runBatch(it, 1, listOf(a), obs(it)) to it.calls.toList()
            }
        val everywhere = { _: Int?, _: List<Pair<Int, Int>> -> true }
        for (a in
            listOf(
                Action("click", target = 0),
                Action("set_text", target = 1, text = "x"),
                Action("scroll", target = 2),
                Action("type", text = "x"),
                Action("key", keys = "enter"),
                Action("key", keys = "back"),
                Action("back"),
                Action("click_at", x = 1, y = 2),
                Action("long_press", x = 1, y = 2),
                Action("drag", x = 1, y = 2, x2 = 3, y2 = 4),
            )) {
            val (result, calls) = run(a, everywhere)
            assertEquals(
                a.op,
                listOf("failed", "Clark will not ${a.op} its own app"),
                listOf(result.stop, result.detail),
            )
            assertEquals(a.op, emptyList<String>(), calls)
        }
        for (a in
            listOf(
                Action("home"),
                Action("key", keys = "recents"),
                Action("open_app", app = "Maps"),
                Action("open_link", url = "https://a.com"),
            )) {
            val (result, calls) = run(a, everywhere)
            assertNull(a.op, result.stop)
            assertEquals(a.op, 1, calls.size)
        }
        // beside another app (split screen): the target's window and every point decide
        assertEquals("failed", run(Action("click", target = 1)) { i, _ -> i == 1 }.first.stop)
        assertNull(run(Action("click", target = 0)) { i, _ -> i == 1 }.first.stop)
        assertEquals("failed", run(Action("drag", x = 1, y = 2, x2 = 3, y2 = 4)) { _, at -> 3 to 4 in at }.first.stop)
        assertEquals(
            "failed",
            run(Action("click", target = 1)) { _, at -> 100 to 120 in at }.first.stop,
        ) // a card over it
    }

    @Test
    fun typedRefusedOnWrongSite() {
        val phone = FakePhone(host = "evil.com")
        val typed = Typed("s3cret-value", apps = listOf(), sites = listOf("a.com"), part = "password")
        val result =
            runBatch(
                phone,
                7,
                listOf(
                    Action("click", target = 0, expect = Expect("group", "Sign in")),
                    Action("set_text", target = 1, expect = Expect("edit", "Password"), typed = typed),
                ),
                obs(phone),
            )
        assertEquals(listOf(7, 1), listOf(result.seq, result.done))
        assertEquals("wrong_site", result.stop)
        assertEquals(listOf("node 0 click"), phone.calls) // nothing typed
        assertFalse(result.toString().contains("s3cret"))

        phone.host = null // the address bar cannot be read
        val unknown = runBatch(phone, 8, listOf(Action("set_text", target = 1, typed = typed)), obs(phone))
        assertEquals("site_unknown", unknown.stop)

        phone.host = "login.a.com"
        phone.nodes = listOf(ROOT, FIELD.copy(states = listOf()), LIST) // a field that shows what was typed
        val fake = phone.nodes.toMutableList()
        val typedUser = Typed("s3cret-value", apps = listOf(), sites = listOf("a.com"), part = "user")
        val ok =
            runBatch(
                object : Phone by phone {
                    override fun read() =
                        phone.read().copy(nodes = fake.map { if (it.i == 1) it.copy(value = "s3cret-value") else it })
                },
                9,
                listOf(Action("set_text", target = 1, typed = typedUser)),
                obs(phone),
            )
        assertNull(ok.stop)
        assertNull(ok.observation.nodes[1].value) // scrubbed from the trailing snapshot
    }

    @Test
    fun passwordOnlyIntoPasswordField() {
        val plain = FIELD.copy(i = 3, name = "User", states = listOf("focused"))
        val phone = FakePhone(app = "notepad", host = null, nodes = listOf(ROOT, FIELD, LIST, plain))
        fun typed(part: String) = Typed("s3cret-value", apps = listOf("notepad"), sites = listOf(), part = part)
        fun run(part: String, target: Int?) =
            runBatch(phone, 1, listOf(Action("set_text", target = target, typed = typed(part))), obs(phone))
        val into = run("password", 3) // a plain field
        assertEquals("wrong_field", into.stop)
        assertEquals("the password goes only into a password field", into.detail)
        val user = run("user", 1) // the password field
        assertEquals("wrong_field", user.stop)
        assertEquals("a user never goes into a password field", user.detail)
        assertEquals("wrong_field", run("totp", 1).stop)
        assertEquals(listOf<String>(), phone.calls) // nothing typed
        assertNull(run("password", 1).stop)
        assertNull(run("user", 3).stop)

        // type without a target: the focused node decides
        phone.nodes = listOf(ROOT, FIELD.copy(states = listOf("password", "focused")), LIST, plain)
        fun typeFocused(part: String) = runBatch(phone, 2, listOf(Action("type", typed = typed(part))), obs(phone))
        assertNull(typeFocused("password").stop)
        assertEquals("wrong_field", typeFocused("user").stop)
        phone.nodes = listOf(ROOT, FIELD, LIST, plain.copy(states = listOf("focused")))
        assertEquals("wrong_field", typeFocused("password").stop)
        assertNull(typeFocused("totp").stop)
        phone.nodes = listOf(ROOT, FIELD, LIST) // nothing focused: a password has nowhere known to go
        assertEquals("wrong_field", typeFocused("password").stop)
    }

    @Test
    fun focusMovedToAPlainFieldIsWrongField() {
        val phone =
            FakePhone(
                app = "notepad",
                host = null,
                nodes = listOf(ROOT, FIELD.copy(states = listOf("password", "focused")), LIST),
            )
        phone.livePassword = false // the keys would reach a plain field though the read said password
        val typed = Typed("s3cret-value", apps = listOf("notepad"), sites = listOf(), part = "password")
        val result = runBatch(phone, 1, listOf(Action("type", typed = typed)), obs(phone))
        assertEquals("wrong_field", result.stop)
        assertEquals("the password goes only into a password field", result.detail)
        assertEquals(listOf<String>(), phone.calls) // no character was sent
        assertFalse(result.toString().contains("s3cret"))
    }

    @Test
    fun actionFallsBackToGesture() {
        val phone = FakePhone(nodeOk = false)
        val result =
            runBatch(
                phone,
                1,
                listOf(
                    Action("click", target = 0),
                    Action("scroll", target = 2, direction = "down"),
                    Action("right_click", target = 0),
                    Action("back"),
                    Action("wait", ms = 50),
                ),
                obs(phone),
            )
        assertNull(result.detail, result.stop)
        assertEquals(5, result.done)
        assertEquals(
            listOf(
                "node 0 click",
                "tap 200 400 1",
                "node 2 scroll_down",
                "swipe 200 500 200 300", // the finger moves up: the content below comes in
                "node 0 long_click",
                "long 200 400 800",
                "global back",
                "sleep 50",
            ),
            phone.calls,
        )
    }

    @Test
    fun aSessionAnswersUntilTheEmergencyStopAndTheNextStartsAgain() {
        val sent = LinkedBlockingQueue<Any>()
        var locked = true
        val phone = FakePhone()
        val control =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { phone },
                { locked },
            )
        fun next() = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")
        control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "locked"), next())
        locked = false
        control.handle(ControlStart("s2", unlock = false)) // the refused session is over: a new one starts
        assertEquals(ControlReady("s2", "ok"), next())
        control.handle(Observe(1, screenshot = true))
        val seen = next() as Observation
        assertEquals(listOf(1, 3), listOf(seen.seq, seen.nodes.size))
        assertFalse(seen.screenshot) // the fake has none to give: no frame follows
        control.handle(Act(2, listOf(Action("click", target = 0))))
        assertEquals(listOf(2, 1), (next() as ActResult).let { listOf(it.seq, it.done) })
        control.handle(ControlEnd("s2", "stopped"))
        assertEquals(ControlEnded("s2", "stopped"), next())
        control.handle(ControlStart("s3", unlock = false))
        assertEquals(ControlReady("s3", "ok"), next())
        control.linkLost()
        assertNull(sent.poll(200, TimeUnit.MILLISECONDS)) // a dropped link: nothing more is sent
    }

    @Test
    fun anEndStopsAWaitTheSystemNeverAnswersAndTheNextSessionStarts() {
        val sent = LinkedBlockingQueue<Any>()
        val phone = FakePhone(nodeOk = false).apply { hang = true }
        val control =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { phone },
                { false },
            )
        fun next() = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")
        control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), next())
        control.handle(Act(1, listOf(Action("click", target = 0)))) // node refused -> a tap that never comes back
        while ("tap 200 400 1" !in phone.calls) Thread.sleep(10)
        control.handle(ControlEnd("other", "stopped")) // another session's late end: ignored
        assertNull(sent.poll(200, TimeUnit.MILLISECONDS))
        control.handle(ControlEnd("s1", "stopped"))
        assertEquals(ControlEnded("s1", "stopped"), next()) // the worker left the wait
        phone.hang = false
        control.handle(ControlStart("s2", unlock = false)) // joins the old worker: it must have ended
        assertEquals(ControlReady("s2", "ok"), next())
    }

    @Test
    fun anEndDuringAnActionThatIgnoresInterruptsStopsTheBatchBeforeItsNextAction() {
        // set_text is a binder call: it finishes even though the session's end interrupted the worker meanwhile
        val phone =
            object : Phone by FakePhone() {
                val calls = mutableListOf<String>()

                override fun node(i: Int, op: String, text: String?) =
                    true.also {
                        calls += op
                        Thread.currentThread().interrupt()
                    }

                override fun tap(x: Int, y: Int, times: Int) = true.also { calls += "tap" }
            }
        try {
            runBatch(
                phone,
                1,
                listOf(Action("set_text", target = 1, text = "x"), Action("click_at", x = 1, y = 2)),
                phone.read(),
            )
            fail("the batch went on after the end")
        } catch (e: InterruptedException) {} finally {
            Thread.interrupted()
        }
        assertEquals(listOf("set_text"), phone.calls) // no gesture after the end
    }

    @Test
    fun aSessionNeverStartsWhileAnEarlierOneStillReleases() {
        val sent = LinkedBlockingQueue<Any>()
        val released = CountDownLatch(1)
        var releases = 0
        val phone = FakePhone()
        // s1's release lasts until the test lets it go
        val fixed =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { phone },
                { false },
                release = { if (releases++ == 0) released.await() },
            )
        fun next() = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")
        fixed.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), next())
        fixed.handle(ControlEnd("s1", "done")) // s1 releases, and its release does not end
        fixed.handle(ControlStart("s2", unlock = false)) // waits for s1
        fixed.handle(ControlEnd("s2", "stopped")) // ends s2 while it waits
        assertEquals(ControlEnded("s2", "stopped"), next())
        fixed.handle(ControlStart("s3", unlock = false)) // must still wait for s1
        assertNull(sent.poll(300, TimeUnit.MILLISECONDS))
        released.countDown()
        assertEquals(ControlReady("s3", "ok"), next())
        fixed.linkLost()
    }

    @Test
    fun clicksComeInScreenshotPixelsAndAreScaledBack() {
        assertEquals(
            listOf(200, 400, 20, 40),
            toScreen(listOf(Action("drag", x = 100, y = 200, x2 = 10, y2 = 20)), 0.5).single().let {
                listOf(it.x, it.y, it.x2, it.y2)
            },
        )
        val sent = LinkedBlockingQueue<Any>()
        val phone = FakePhone().apply { shot = Shot(byteArrayOf(1, 2), 0.5) }
        val control =
            Control(
                {
                    sent.put(it)
                    true
                },
                {
                    sent.put(it)
                    true
                },
                { phone },
                { false },
            )
        fun next() = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")
        control.handle(ControlStart("s1", unlock = false))
        next()
        control.handle(Observe(1, screenshot = true))
        assertEquals(true, (next() as Observation).screenshot)
        assertEquals(
            listOf<Any>(BinaryFrame.SCREEN, 1L, 2),
            BinaryFrame.unpack(next() as ByteArray).let { listOf(it.first, it.second, it.third.size) },
        )
        control.handle(Act(2, listOf(Action("click_at", x = 100, y = 300))))
        next()
        assertEquals("tap 200 600 1", phone.calls.last())
        control.linkLost()
    }

    @Test
    fun aChangedTargetStopsTheBatch() {
        val phone = FakePhone()
        val last = obs(phone)
        phone.nodes = listOf(ROOT.copy(name = "Pay now"), FIELD, LIST)
        val result = runBatch(phone, 2, listOf(Action("click", target = 0, expect = Expect("group", "Sign in"))), last)
        assertEquals("mismatch", result.stop)
        assertEquals(emptyList<String>(), phone.calls)
    }

    @Test
    fun openLinkIntent() {
        val phone = FakePhone()
        for (url in
            listOf(
                "file:///sdcard/x",
                "javascript:alert(1)",
                "intent://x#Intent;end",
                "tel:123",
                "http://",
                "",
                "https:a.com",
                " https://a.com",
                "\thttps://a.com",
                "https://a.com\n",
                "https://a\u0000.com",
                "https://a.com/\u2003x",
                "https://a.com/\u200bx",
            )) {
            val r = runBatch(phone, 1, listOf(Action("open_link", url = url)), obs(phone))
            assertEquals(url, listOf(0, "failed"), listOf(r.done, r.stop))
        }
        assertEquals(emptyList<String>(), phone.calls)
        val ok =
            runBatch(
                phone,
                2,
                listOf(
                    Action("open_link", url = "https://example.com/a?b=1"),
                    Action("open_link", url = "HTTP://a.com"),
                ),
                obs(phone),
            )
        assertEquals(listOf(2, null), listOf(ok.done, ok.stop))
        assertEquals(listOf("link https://example.com/a?b=1", "link HTTP://a.com"), phone.calls)
        assertEquals(
            listOf(0, "failed"),
            runBatch(phone, 3, listOf(Action("open_link")), obs(phone)).let { listOf(it.done, it.stop) },
        )
    }

    @Test
    fun clarksOwnAppIsNotOpened() { // on the watch opening it is opening a talk
        fun opened(app: String, watch: Boolean): ActResult {
            val phone = FakePhone()
            val device =
                object : Phone by phone {
                    override fun openApp(name: String) =
                        refuseOwn(name, "com.aston4215.clark", watch).let { phone.openApp(name) }
                }
            return runBatch(device, 1, listOf(Action("open_app", app = app)), obs(phone))
        }
        val refused = opened("com.aston4215.clark", watch = true)
        assertEquals(listOf(0, "failed", OWN_APP), listOf(refused.done, refused.stop, refused.detail))
        assertEquals(1, opened("com.kakao.talk", watch = true).done)
        assertEquals(listOf(0, "failed"), opened("com.aston4215.clark", watch = false).let { listOf(it.done, it.stop) })
    }

    /** A phone whose sleep really passes a little time, so a wait with a deadline ends. */
    private fun ticking(phone: FakePhone, onRead: () -> Unit = {}) =
        object : Phone by phone {
            override fun read(): Observation = phone.read().also { onRead() }

            override fun sleep(ms: Long) {
                Thread.sleep(2)
                phone.calls += "poll"
            }
        }

    @Test
    fun waitTextPolls() {
        val phone = FakePhone()
        var reads = 0
        val screen =
            ticking(phone) { if (++reads == 4) phone.nodes = phone.nodes + LIST.copy(i = 9, name = "Done loading") }
        val found = runBatch(screen, 1, listOf(Action("wait_text", text = "done loading", seconds = 30.0)), obs(phone))
        assertEquals(listOf(1, null), listOf(found.done, found.stop))
        assertEquals(listOf("poll", "poll"), phone.calls.filter { it == "poll" }.take(2))

        phone.calls.clear()
        val value = phone.nodes.map { if (it.i == 2) it.copy(value = "Progress 100%") else it }
        phone.nodes = value
        assertNull(runBatch(screen, 2, listOf(Action("wait_text", text = "100%", seconds = 1.0)), obs(phone)).stop)

        val gone =
            runBatch(
                screen,
                3,
                listOf(Action("wait_text", text = "never", seconds = 0.05), Action("click", target = 0)),
                obs(phone),
            )
        assertEquals(
            listOf(0, "not_found", "text did not appear within 0.05 s"),
            listOf(gone.done, gone.stop, gone.detail),
        )
        assertFalse(phone.calls.any { it.startsWith("node") }) // the click after the failed wait never ran
        assertEquals(
            listOf(0, "failed"),
            runBatch(screen, 4, listOf(Action("wait_text", seconds = 1.0)), obs(phone)).let {
                listOf(it.done, it.stop)
            },
        )
    }

    @Test
    fun waitTextIgnoresTypedValues() {
        val phone = FakePhone()
        val edit = Node(5, 0, "edit", "Status", "Saved", listOf(), listOf(0, 0, 1, 1), null, listOf("set_text"))
        val pw = edit.copy(i = 6, name = "Pw", value = null, states = listOf("password"), actions = listOf())
        phone.nodes = listOf(ROOT, edit, pw)
        val screen = ticking(phone)
        val r = runBatch(screen, 1, listOf(Action("wait_text", text = "Saved", seconds = 0.05)), obs(phone))
        assertEquals(listOf(0, "not_found"), listOf(r.done, r.stop))
        phone.nodes = listOf(ROOT, edit, LIST.copy(i = 7, name = "Saved"))
        assertEquals(
            1,
            runBatch(screen, 2, listOf(Action("wait_text", text = "saved", seconds = 0.05)), obs(phone)).done,
        )
        phone.nodes = listOf(ROOT, edit.copy(role = "text", actions = listOf()))
        assertEquals(
            1,
            runBatch(screen, 3, listOf(Action("wait_text", text = "Saved", seconds = 0.05)), obs(phone)).done,
        )
    }

    @Test
    fun windowOpsFailOnAndroid() {
        val phone = FakePhone()
        for (op in listOf("focus", "minimize", "maximize", "restore", "close", "move", "resize")) {
            val r = runBatch(phone, 1, listOf(Action(op, x = 1, y = 2, width = 3, height = 4)), obs(phone))
            assertEquals(op, listOf(0, "failed", "window actions are Windows only"), listOf(r.done, r.stop, r.detail))
        }
        assertEquals(emptyList<String>(), phone.calls)
    }

    @Test
    fun longPressMs() {
        val phone = FakePhone()
        val r =
            runBatch(
                phone,
                1,
                listOf(
                    Action("long_press", x = 10, y = 20, ms = 1500),
                    Action("long_press", x = 10, y = 20),
                    Action("long_press", target = 0, ms = 300),
                    Action("long_press", x = 10, y = 20, ms = 60_000),
                ),
                obs(phone),
            )
        assertEquals(listOf(4, null), listOf(r.done, r.stop))
        assertEquals(
            listOf("long 10 20 1500", "long 10 20 800", "long 200 400 300", "long 10 20 $LONG_PRESS_MAX_MS"),
            phone.calls,
        )
        assertEquals(
            listOf(20, 40),
            toScreen(listOf(Action("long_press", x = 10, y = 20)), 0.5).first().let { listOf(it.x, it.y) },
        )
    }

    // A PIN screen: number keys and no text field (act.py's PAD and PIN).
    private val KEYS =
        (0..9).map { d ->
            Node(10 + d, 0, "button", "$d", null, listOf(), listOf(d, 0, d + 1, 1), "key$d", listOf("click"))
        }
    private val PAD = listOf(ROOT) + KEYS
    private val PIN = "2580"
    private val PIN_APP = "com.ubintis.smartlogin"

    private fun pin(
        value: String = PIN,
        apps: List<String> = listOf(PIN_APP),
        sites: List<String> = listOf(),
        part: String = "password",
    ) = Action("keypad", typed = Typed(value, apps, sites, part))

    private fun pad(nodes: List<Node> = PAD, app: String = PIN_APP, host: String? = null) =
        FakePhone(app = app, host = host, nodes = nodes)

    private fun presses(phone: FakePhone) = phone.calls.filter { it.startsWith("node") }

    @Test
    fun keypadPressesOneKeyPerDigit() {
        val phone = pad()
        val r = runBatch(phone, 1, listOf(pin()), obs(phone))
        assertEquals(r.detail, listOf(1, null), listOf(r.done, r.stop))
        assertEquals(listOf("node 12 click", "node 15 click", "node 18 click", "node 10 click"), presses(phone))
        assertFalse(r.toString().contains(PIN)) // the value reaches no result: only plain key presses
    }

    /** A scrambled pad is laid out anew for every press: the next digit's key is the one named for it *now*. */
    @Test
    fun keypadFindsEachKeyOnAFreshRead() {
        val phone = pad()
        var pressed = 0
        val screen =
            object : Phone by phone {
                override fun node(i: Int, op: String, text: String?): Boolean =
                    phone.node(i, op, text).also {
                        pressed += 1
                        phone.nodes = listOf(ROOT) + KEYS.map { k -> k.copy(name = "${(k.i - 10 + pressed) % 10}") }
                    }
            }
        assertEquals(1, runBatch(screen, 1, listOf(pin()), obs(phone)).done)
        assertEquals(listOf("node 12 click", "node 14 click", "node 16 click", "node 17 click"), presses(phone))
    }

    /** Nine keys, two keys for one digit, or none: a pad is never guessed at, and the reason names no digit. */
    @Test
    fun keypadRefusedWithoutAWholeNumberKeypad() {
        for (nodes in
            listOf(PAD.filter { it.rid != "key7" }, PAD + KEYS[5].copy(i = 20, rid = "key5b"), listOf(ROOT))) {
            val phone = pad(nodes)
            val r = runBatch(phone, 1, listOf(pin()), obs(phone))
            assertEquals(listOf(0, "failed", NO_KEYPAD), listOf(r.done, r.stop, r.detail))
            assertEquals(emptyList<String>(), presses(phone))
        }
        assertFalse(NO_KEYPAD.any { c -> c.isDigit() })
    }

    @Test
    fun keypadRefusesAValueThatIsNotAllDigits() {
        for (value in listOf("25 80", "pw-1", "", "١٢٣٤")) {
            val phone = pad()
            val r = runBatch(phone, 1, listOf(pin(value)), obs(phone))
            assertEquals(value, listOf(0, "failed", KEYPAD_DIGITS), listOf(r.done, r.stop, r.detail))
            assertEquals(emptyList<String>(), presses(phone))
        }
    }

    @Test
    fun keypadRefusedOutsideTheCredentialsApp() {
        val phone = pad(app = "com.android.chrome", host = "evil.com")
        val r = runBatch(phone, 1, listOf(pin(sites = listOf("good.example"))), obs(phone))
        assertEquals(listOf(0, "wrong_site"), listOf(r.done, r.stop))
        assertEquals(emptyList<String>(), presses(phone))
    }

    /** The rest of the PIN never lands in the app that took the foreground mid-entry. */
    @Test
    fun keypadStopsWhenAnotherAppComesToTheFront() {
        val phone = pad()
        val screen =
            object : Phone by phone {
                override fun node(i: Int, op: String, text: String?): Boolean =
                    phone.node(i, op, text).also { phone.app = "com.android.chrome" }
            }
        val r = runBatch(screen, 1, listOf(pin()), obs(phone))
        assertEquals(listOf(0, "failed", KEYPAD_MOVED), listOf(r.done, r.stop, r.detail))
        assertEquals(listOf("node 12 click"), presses(phone)) // the first key, and nothing after it
    }

    @Test
    fun keypadRefusedWhileAFieldThatShowsItsTextHasTheFocus() {
        val shown = PAD + FIELD.copy(i = 21, name = "User", states = listOf("focused"))
        val phone = pad(shown)
        val r = runBatch(phone, 1, listOf(pin()), obs(phone))
        assertEquals(listOf(0, "wrong_field", fieldDetail("password")), listOf(r.done, r.stop, r.detail))
        assertEquals(emptyList<String>(), presses(phone))
        val hidden = pad(PAD + FIELD.copy(i = 21, states = listOf("password", "focused"))) // where a PIN belongs
        assertEquals(1, runBatch(hidden, 1, listOf(pin()), obs(hidden)).done)
    }

    /**
     * An app with an overlay permission can draw a whole pad over the credential's app: only the active app's own keys
     * are pressed, as `Unlock.bouncer` takes the keyguard's windows only.
     */
    @Test
    fun keypadNeverPressesAKeyAnotherWindowDraws() {
        val phone = pad()
        val screen =
            object : Phone by phone {
                override fun inApp(i: Int) = i < 10 // the keys are in another window
            }
        val r = runBatch(screen, 1, listOf(pin()), obs(phone))
        assertEquals(listOf(0, "failed", NO_KEYPAD), listOf(r.done, r.stop, r.detail))
        assertEquals(emptyList<String>(), presses(phone))
    }

    /**
     * A PIN screen shows what it took in a plain element, whose text `toNodes` reports as the name and never as a
     * value: a value-only scrub would hand the model the digits it must not see.
     */
    @Test
    fun resultScrubsTypedValueShownAsAName() {
        val phone = pad()
        val screen =
            object : Phone by phone {
                override fun node(i: Int, op: String, text: String?): Boolean =
                    phone.node(i, op, text).also {
                        phone.nodes = PAD + Node(30, 0, "text", PIN, null, listOf(), listOf(0, 0, 1, 1), null, listOf())
                    }
            }
        val r = runBatch(screen, 1, listOf(pin()), obs(phone))
        assertEquals(1, r.done)
        assertFalse(r.toString().contains(PIN))
        assertEquals(listOf(""), r.observation.nodes.filter { it.i == 30 }.map { it.name })
    }

    @Test
    fun keypadWithoutACredentialIsRefused() {
        val phone = pad()
        val r = runBatch(phone, 1, listOf(Action("keypad")), obs(phone))
        assertEquals(listOf(0, "failed", KEYPAD_NEEDS_CREDENTIAL), listOf(r.done, r.stop, r.detail))
        assertEquals(emptyList<String>(), presses(phone))
    }

    /** contracts/device/batch_cases.json: the outcomes act.py `run_batch` gives (test_batch_cases.py reads it too). */
    @Test
    fun batchCasesMatchPython() {
        val file =
            File(System.getProperty("clark.samples") ?: error("clark.samples is not set"))
                .resolveSibling("batch_cases.json")
        val all = Json.parseToJsonElement(file.readText()).jsonObject
        val nodes = all.getValue("nodes").jsonArray
        val cases = all.getValue("cases").jsonArray
        assertEquals(17, cases.size)
        for (case in cases) {
            val c = case.jsonObject
            val now = c["now"]?.jsonObject ?: JsonObject(emptyMap())
            val screen = nodes.mapNotNull { n ->
                val change = now[n.jsonObject.getValue("i").jsonPrimitive.content] ?: JsonObject(emptyMap())
                if (change is JsonNull) null
                else wire.decodeFromJsonElement(Node.serializer(), JsonObject(n.jsonObject + change.jsonObject))
            }
            val last =
                Observation(
                    "notes",
                    null,
                    nodes.map { wire.decodeFromJsonElement(Node.serializer(), it) },
                    false,
                    400,
                    800,
                    0,
                )
            val actions = c.getValue("actions").jsonArray.map { wire.decodeFromJsonElement(Action.serializer(), it) }
            val res = runBatch(FakePhone(app = "notes", host = null, nodes = screen), 1, actions, last)
            val stop = c.getValue("stop").let { if (it is JsonNull) null else it.jsonPrimitive.content }
            assertEquals(
                "${c.getValue("name")}: ${res.detail}",
                c.getValue("done").jsonPrimitive.int to stop,
                res.done to res.stop,
            )
        }
    }
}
