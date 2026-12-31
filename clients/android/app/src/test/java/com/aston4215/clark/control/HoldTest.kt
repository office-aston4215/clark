package com.aston4215.clark.control

import android.accessibilityservice.AccessibilityServiceInfo
import com.aston4215.clark.Act
import com.aston4215.clark.ActResult
import com.aston4215.clark.Action
import com.aston4215.clark.ControlEnd
import com.aston4215.clark.ControlEnded
import com.aston4215.clark.ControlReady
import com.aston4215.clark.ControlStart
import com.aston4215.clark.Look
import com.aston4215.clark.Looked
import com.aston4215.clark.NOTICE_SECONDS
import java.util.Collections
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test

/** Records what a session shows and moves; `pips` answer `pip()` in turn, the last one repeating. */
internal class FakeScreen(
    @Volatile var inUse: Boolean = false,
    vararg pips: List<Int>?,
    touchTakes: Boolean = false,
    private val locks: Boolean = false,
    private val recent: Boolean = false,
) : Screen {
    override val isWatch = touchTakes
    val log: MutableList<String> = Collections.synchronizedList(mutableListOf())
    private val pips = pips.toMutableList()
    @Volatile var off: (() -> Unit)? = null
    @Volatile var touchable = false
    @Volatile var now = 0L // the system-use clock
    /** What the system shows when the watch starts: "home", "shade". */
    @Volatile var shown = emptySet<String>()
    val system = SystemUse({ now }, touchTakes = touchTakes)
    /** The notice's Stop, and what happens during its seconds. */
    @Volatile var stop: (() -> Unit)? = null
    @Volatile var onSleep: () -> Unit = {}

    override fun inUse(clarksUnlock: Boolean) = inUse && (!clarksUnlock || recent)

    override fun notice(shown: Boolean, purpose: String?, onStop: (() -> Unit)?) {
        stop = onStop
        log += "notice $shown" + (purpose?.let { " $it" } ?: "")
    }

    override fun hold(shown: Boolean): Boolean {
        log += "hold $shown"
        touchable = shown
        return shown && locks
    }

    override fun touchable(on: Boolean) {
        touchable = on
    }

    override fun letGo() {
        log += "let go"
    }

    @Volatile var borderFails = false

    override fun border(shown: Boolean) {
        log += "border $shown"
        if (shown && borderFails) throw IllegalStateException("no overlay")
    }

    override fun onScreenOff(run: (() -> Unit)?) {
        off = run
        log += "screen-off ${run != null}"
    }

    override fun onSystemUse(run: (() -> Unit)?) {
        system.watch(run, if (run != null) shown else emptySet())
        log += "system-use ${run != null}"
    }

    override fun wake() {
        log += "wake"
    }

    override fun pip(): List<Int>? = if (pips.size > 1) pips.removeAt(0) else pips.firstOrNull()

    override fun closePip() = true.also { log += "close pip" }

    override fun size() = 1080 to 2340

    override fun swipe(x: Int, y: Int, x2: Int, y2: Int) = true.also { log += "swipe $x $y $x2 $y2" }

    override fun sleep(ms: Long) {
        log += "sleep $ms"
        onSleep()
    }

    fun await(entry: String) {
        val until = System.nanoTime() + TimeUnit.SECONDS.toNanos(5)
        while (entry !in log) if (System.nanoTime() > until) fail("never: $entry in $log") else Thread.sleep(10)
    }
}

/** A Control whose take and release are a Takeover of `screen`, as LinkService wires them. */
internal class Held(
    val screen: FakeScreen,
    @Volatile var phone: Phone? = FakePhone(),
    barred: (Boolean) -> String? = { null },
) {
    val sent = LinkedBlockingQueue<Any>()
    private val takeover = Takeover({ screen }) { control.takeBack() }
    val control: Control =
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
            watch = takeover::watch,
            take = takeover::take,
            release = takeover::release,
            barred = barred,
            letGo = takeover::letGo,
        )

    fun next(): Any = sent.poll(5, TimeUnit.SECONDS) ?: error("nothing sent")
}

class HoldTest {
    @Test
    fun screenOffDuringControlIsTakeBack() {
        val s = Held(FakeScreen())
        s.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), s.next())
        s.screen.off!!() // the side key
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertTrue("wake" in s.screen.log)
        assertNull(s.screen.off) // no longer watched
        assertTrue("hold false" in s.screen.log && "border false" in s.screen.log)
    }

    @Test
    fun overlayPassesOnlyDuringGesture() {
        val screen = FakeScreen().apply { hold(true) }
        assertEquals(false, passing(screen) { screen.touchable })
        assertTrue(screen.touchable)
        try {
            passing(screen) { throw InterruptedException() } // a gesture the session's end cut short
        } catch (e: InterruptedException) {}
        assertTrue(screen.touchable)
    }

    @Test
    fun aGestureTheSessionsEndCutsShortIsCancelledBeforeTheHoldIsBack() {
        val screen = FakeScreen().apply { hold(true) }
        val cancelled = mutableListOf<Boolean>()
        fun run(gesture: () -> Unit) = runCatching {
            passing(
                screen,
                cancel = {
                    cancelled += screen.touchable
                    error("the service is gone")
                },
                gesture,
            )
        }
            .exceptionOrNull()
        assertTrue(run { throw InterruptedException() } is InterruptedException) // the end stays the reason
        assertEquals(listOf(false), cancelled)
        assertTrue(screen.touchable)
        run {}
        run { error("not dispatched") }
        assertEquals("only for an end", 1, cancelled.size)
    }

    @Test
    fun theHoldKeepsTheScreenOnThroughEveryGesture() {
        // a screen timeout during a long session must never read as the side key's take-back
        val keep = android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        val notTouchable = android.view.WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE
        assertEquals(keep, HOLD_FLAGS and keep)
        assertEquals(0, HOLD_FLAGS and notTouchable)
        val passing = touchable(HOLD_FLAGS, false)
        assertEquals(listOf(keep, notTouchable), listOf(passing and keep, passing and notTouchable))
        assertEquals(HOLD_FLAGS, touchable(passing, true))
        assertEquals(notTouchable, SHOWN_FLAGS and notTouchable) // the notice and the border never take a touch
    }

    @Test
    fun aGestureDuringControlPassesTheHold() {
        val screen = FakeScreen()
        val s =
            Held(
                screen,
                object : Phone by FakePhone() {
                    override fun tap(x: Int, y: Int, times: Int) = passing(screen) { !screen.touchable }
                },
            )
        s.control.handle(ControlStart("s1", unlock = false))
        s.next()
        s.control.handle(Act(1, listOf(Action("click_at", x = 1, y = 2))))
        assertEquals(1, (s.next() as ActResult).done)
        assertTrue(screen.touchable) // held again after it
        s.control.linkLost()
    }

    @Test
    fun borderShownOnlyWhileInControl() {
        val s = Held(FakeScreen(inUse = true))
        s.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), s.next())
        assertEquals(
            listOf(
                "screen-off true",
                "notice true",
                "sleep ${NOTICE_SECONDS * 1000L}",
                "notice false",
                "hold true",
                "system-use true",
                "border true",
            ),
            s.screen.log,
        )
        s.control.handle(ControlEnd("s1", "done"))
        s.screen.await("border false")
        val quiet = Held(FakeScreen(inUse = false)) // not in use: no notice, the border at once
        quiet.control.handle(ControlStart("s2", unlock = false))
        quiet.next()
        assertEquals(listOf("screen-off true", "hold true", "system-use true", "border true"), quiet.screen.log)
        quiet.control.linkLost()
        quiet.screen.await("border false")
    }

    @Test
    fun borderFailureRefusesSession() {
        val s = Held(FakeScreen().apply { borderFails = true })
        s.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "no_border"), s.next())
        assertTrue("hold false" in s.screen.log && "border false" in s.screen.log) // released before the answer
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS)) // nothing else: no ok, no ended
    }

    @Test
    fun noNoticeAfterClarksOwnUnlock() {
        val screen = FakeScreen(inUse = true) // unlocked by Clark a moment ago: on and unlocked, yet not in use (D-J)
        val takeover = Takeover({ screen }) {}
        takeover.watch()
        takeover.take(notice = false)
        assertEquals(listOf("screen-off true", "hold true", "system-use true", "border true"), screen.log)
        takeover.release()
    }

    @Test
    fun aRetryRightAfterTheOwnersInputGetsTheNoticeThoughClarkUnlocked() {
        val screen = FakeScreen(inUse = true, recent = true) // taken back or locked by the owner a moment ago
        val takeover = Takeover({ screen }) {}
        takeover.watch()
        takeover.take(notice = false)
        assertEquals(
            listOf(
                "screen-off true",
                "notice true",
                "sleep ${NOTICE_SECONDS * 1000L}",
                "notice false",
                "hold true",
                "system-use true",
                "border true",
            ),
            screen.log,
        )
        takeover.release()
    }

    @Test
    fun aRefusalDuringTheNoticeEndsTheSessionBeforeItStarts() {
        val screen = FakeScreen(inUse = true)
        screen.onSleep = {
            screen.off!!()
            Thread.sleep(5_000)
        } // the side key; the end interrupts the wait
        val s = Held(screen)
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertTrue(screen.log.toString(), "notice false" in screen.log && "hold true" !in screen.log)
    }

    @Test
    fun underTheTouchLockOnlyTheSideKeyTakesThePhoneBack() {
        val s = Held(FakeScreen(locks = true))
        s.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), s.next())
        val system = s.screen.system
        system.down()
        system.cancelled() // a palm, or an edge touch the system took
        system.seen(setOf("home", "shade")) // no hand of the owner's: the lock keeps these gestures from them
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        s.screen.off!!()
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        s.screen.await("hold false")
    }

    @Test
    fun theLocksFlagLeavesTheOthersAlone() {
        val flag = AccessibilityServiceInfo.FLAG_REQUEST_TOUCH_EXPLORATION_MODE
        val others =
            AccessibilityServiceInfo.FLAG_REPORT_VIEW_IDS or AccessibilityServiceInfo.FLAG_RETRIEVE_INTERACTIVE_WINDOWS
        assertEquals(others or flag, touchLocked(others, true))
        assertEquals(others, touchLocked(others or flag, false))
    }

    @Test
    fun onlyAnInjectedTouchPassesTheLock() {
        assertTrue(injected(-1) && injected(0)) // Android 17's and an earlier injector's
        assertTrue(!injected(1) && !injected(4)) // a touchscreen
    }

    @Test
    fun theOwnersHomeIsTakeBack() {
        // in use, with a PIP stashed mostly off screen: a take-back never drags it back, as after the side key
        val s = Held(FakeScreen(true, listOf(800, 0, 1000, 100), listOf(1000, 0, 1200, 100)))
        s.control.handle(ControlStart("s1", unlock = false))
        assertEquals(ControlReady("s1", "ok"), s.next())
        s.screen.system.seen(setOf("home")) // the owner's home or recents gesture
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        s.screen.await("system-use false")
        assertTrue("wake" !in s.screen.log) // the screen is on
        assertEquals(1, s.screen.log.count { it.startsWith("swipe") }) // the stash only
    }

    /** A session whose global actions open what ControlService's would, as Clark's own; its taps open nothing. */
    private fun clarks(screen: FakeScreen) =
        Held(
                screen,
                object : Phone by FakePhone() {
                    override fun global(name: String): Boolean {
                        val opens = if (name == "notifications") "shade" else "home"
                        return screen.system.own(setOf(opens)) {
                            if (name != "back") screen.system.seen(setOf(opens)) // a back within the app opens nothing
                            true
                        }
                    }

                    override fun tap(x: Int, y: Int, times: Int) = screen.system.own { true }
                },
            )
            .also {
                it.control.handle(ControlStart("s1", unlock = false))
                it.next()
            }

    @Test
    fun clarksOwnHomeIsNot() {
        val screen = FakeScreen()
        val s = clarks(screen)
        s.control.handle(Act(1, listOf(Action("key", keys = "home"))))
        assertEquals(1, (s.next() as ActResult).done)
        screen.now += OWN_SETTLE_MS - 1
        screen.system.seen(setOf("home")) // a late event of Clark's own home
        screen.now += OWN_SETTLE_MS
        screen.system.seen(setOf("home")) // the recheck after the settle: the launcher still up, expected
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        screen.system.seen(setOf("home", "shade")) // the owner pulls the shade down over it
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
    }

    @Test
    fun clarksOwnNotificationsAreNot() {
        val screen = FakeScreen()
        val s = clarks(screen)
        s.control.handle(Act(1, listOf(Action("key", keys = "notifications"))))
        assertEquals(1, (s.next() as ActResult).done)
        screen.now += OWN_SETTLE_MS
        screen.system.seen(setOf("shade"))
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        s.control.linkLost()
    }

    @Test
    fun anExpectationIsNotCarriedToTheNextAction() {
        val screen = FakeScreen()
        val s = clarks(screen)
        // Clark's back, expecting the home screen that does not come, then a tap; the owner's home during its settle
        s.control.handle(Act(1, listOf(Action("key", keys = "back"), Action("click_at", x = 1, y = 2))))
        assertEquals(2, (s.next() as ActResult).done)
        screen.system.seen(setOf("home"))
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        screen.now += OWN_SETTLE_MS
        screen.system.seen(setOf("home")) // the recheck after the settle
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
    }

    @Test
    fun anExpectationIsUsedOnce() {
        val screen = FakeScreen()
        val s = clarks(screen)
        s.control.handle(Act(1, listOf(Action("key", keys = "home")))) // the home screen comes, as expected
        assertEquals(1, (s.next() as ActResult).done)
        screen.system.seen(emptySet()) // the owner opens an app over it while Clark's home settles...
        screen.system.seen(setOf("home")) // ...and goes home again
        screen.now += OWN_SETTLE_MS
        screen.system.seen(setOf("home"))
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
    }

    @Test
    fun theOwnersShadeDuringClarksSettleIsTakeBackAfterIt() {
        val screen = FakeScreen()
        val s = clarks(screen)
        s.control.handle(Act(1, listOf(Action("click_at", x = 1, y = 2))))
        assertEquals(1, (s.next() as ActResult).done)
        screen.system.seen(setOf("shade")) // the owner, while Clark's tap settles: pending
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        screen.now += OWN_SETTLE_MS
        screen.system.seen(setOf("shade")) // the recheck after the settle: still shown
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
    }

    @Test
    fun theOwnersShadeIsTakeBack() {
        val s = Held(FakeScreen().apply { shown = setOf("home") }) // Clark starts on the home screen
        s.control.handle(ControlStart("s1", unlock = false))
        s.next()
        s.screen.system.seen(setOf("home")) // no change
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        s.screen.system.seen(setOf("home", "shade"))
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
    }

    @Test
    fun aTouchTheSystemTookIsTakeBackEvenWhileClarkActs() {
        val s = Held(FakeScreen())
        s.control.handle(ControlStart("s1", unlock = false))
        s.next()
        val system = s.screen.system
        system.own { // Clark's gesture makes the hold not touchable under an owner's touch, which it cancels
            system.down()
            system.flipped()
            system.cancelled()
        }
        system.cancelled() // a cancel without a touch the hold received
        system.down()
        system.up() // a plain touch the hold swallowed
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
        system.own { // the owner's back gesture during Clark's action, the hold touchable throughout
            system.down()
            system.cancelled()
        }
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
    }

    @Test
    fun nothingAfterTheSessionEnded() {
        val s = Held(FakeScreen())
        s.control.handle(ControlStart("s1", unlock = false))
        s.next()
        s.control.handle(ControlEnd("s1", "done"))
        s.screen.await("system-use false")
        s.screen.system.seen(setOf("home", "shade"))
        s.screen.system.down()
        s.screen.system.cancelled()
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test
    fun theNoticeSaysWhatForAndGoes() {
        val screen = FakeScreen(inUse = true)
        val takeover = Takeover({ screen }) {}
        takeover.watch()
        takeover.take(purpose = "Read the mail")
        assertTrue("notice true Read the mail" in screen.log && "notice false" in screen.log)
        takeover.release()
    }

    // The watch: a touch, Stop, taking it off, or a call or an alarm gives it back.

    @Test
    fun aTouchTakesTheWatchBack() {
        var back = 0
        val use = SystemUse({ 10_000 }, touchTakes = true)
        use.watch({ back++ }, emptySet())
        use.down()
        assertEquals(1, back)
        val phone = SystemUse({ 10_000 })
        phone.watch({ back++ }, emptySet())
        phone.down()
        phone.cut()
        assertEquals(1, back) // on the phone the hold only swallows it
    }

    @Test
    fun aTouchDuringClarksGestureTakesTheWatchBackAndTheGestureItselfDoesNot() {
        var back = 0
        val use = SystemUse({ 10_000 }, touchTakes = true)
        use.watch({ back++ }, emptySet())
        use.own {
            use.flipped(through = true)
            use.down() // Clark's own tap, met by a hold whose new flags are not in force yet
            assertEquals(0, back)
            use.cut() // the owner's touch: the system cancels Clark's gesture for it
        }
        assertEquals(1, back)
        use.flipped()
        use.down() // held again: the owner's
        assertEquals(2, back)
        use.watch(null, emptySet())
        use.down()
        use.cut()
        assertEquals("nothing after the end", 2, back)
    }

    @Test
    fun aTouchEndsTheSessionOnTheWatch() {
        val s = Held(FakeScreen(true, touchTakes = true))
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "ok"), s.next())
        s.screen.system.down()
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertTrue("hold false" in s.screen.log && "border false" in s.screen.log)
    }

    @Test
    fun stopOnTheNoticeEndsTheSessionBeforeItStarts() {
        val screen = FakeScreen(true)
        screen.onSleep = {
            screen.stop!!()
            Thread.sleep(5_000)
        } // the end interrupts the wait
        val s = Held(screen)
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertTrue("notice false" in screen.log)
        assertTrue(screen.log.toString(), "hold true" !in screen.log && "border true" !in screen.log)
    }

    @Test
    fun aWatchThatIsNotWornIsNotTaken() {
        val s = Held(FakeScreen(true), barred = { "not_worn" })
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "not_worn"), s.next())
        assertEquals(emptyList<String>(), s.screen.log) // no notice, no hold
        s.control.handle(Look(1, screenshot = false))
        val looked = s.next() as Looked
        assertEquals(listOf("control_off", 0), listOf(looked.outcome, looked.nodes.size))
    }

    @Test
    fun aWatchTakenOffOrLockedDuringTheNoticeIsNotTaken() {
        val screen = FakeScreen(true)
        var why: String? = null
        screen.onSleep = { why = "locked" }
        val s = Held(screen, barred = { why })
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "locked"), s.next())
        screen.await("border false")
    }

    @Test
    fun nothingIsDoneOnAWatchThatMayNoLongerBeUsed() {
        var why: String? = null
        val phone = FakePhone()
        val s = Held(FakeScreen(), phone, barred = { why })
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "ok"), s.next())
        why = "not_worn" // and no word of it reached the session
        s.control.handle(Act(1, listOf(Action("click_at", x = 1, y = 2))))
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertEquals(emptyList<String>(), phone.calls)
        s.screen.await("border false")
    }

    @Test
    fun aRingingWatchIsBusy() {
        val s = Held(FakeScreen(true), barred = { "busy" })
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "busy"), s.next())
        assertEquals("nothing over the ring", emptyList<String>(), s.screen.log)
        assertNull(s.sent.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test
    fun aRingDuringTheNoticeRefusesTheStartAndLaterTakesTheWatchBack() {
        fun started(why: String?, ring: Boolean): Held {
            val screen = FakeScreen(true, touchTakes = true)
            var now: String? = null
            val s = Held(screen, barred = { now })
            if (ring)
                screen.onSleep = {
                    now = why
                    s.control.makeWay()
                    Thread.sleep(5_000)
                }
            s.control.handle(ControlStart("s1", unlock = true))
            return s
        }
        assertEquals(ControlReady("s1", "busy"), started(null, true).next()) // before `barred` knows of the ring
        assertEquals(ControlReady("s1", "not_worn"), started("not_worn", true).next())
        val running = started(null, false)
        assertEquals(ControlReady("s1", "ok"), running.next())
        running.control.makeWay()
        assertEquals(ControlEnded("s1", "taken_back"), running.next())
        assertTrue(running.screen.log.indexOf("let go") in 0 until running.screen.log.indexOf("hold false"))
        assertNull(running.sent.poll(200, TimeUnit.MILLISECONDS))
    }

    @Test
    fun aRingEndsControlOfThePhoneAndUnlocksTouchAtOnce() {
        val running = Held(FakeScreen(true))
        running.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "ok"), running.next())
        running.control.makeWay()
        assertEquals(ControlEnded("s1", "taken_back"), running.next())
        assertTrue(
            running.screen.log.toString(),
            "hold false" in running.screen.log && "border false" in running.screen.log,
        )
        // In the notice: refused, and Clark never takes the phone.
        val screen = FakeScreen(true)
        val s = Held(screen)
        screen.onSleep = {
            s.control.makeWay()
            Thread.sleep(5_000)
        }
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "busy"), s.next())
        assertTrue(screen.log.toString(), "hold true" !in screen.log)
    }

    @Test
    fun aCallThatClarkDialedDoesNotEndItsControl() {
        val phone = FakePhone()
        var call = false
        val s = Held(FakeScreen(), phone, barred = { running -> "busy".takeIf { call && !running } })
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "ok"), s.next())
        call = true
        s.control.handle(Act(1, listOf(Action("click_at", x = 1, y = 2))))
        assertTrue(s.next() is ActResult)
        assertEquals(1, phone.calls.size)
        s.control.handle(ControlEnd("s1", "done"))
        s.screen.await("border false")
        s.control.handle(ControlStart("s2", unlock = true)) // but no new control during a call
        assertEquals(ControlReady("s2", "busy"), s.next())
    }

    @Test
    fun homeDuringTheNoticeTakesTheWatchBack() {
        for (home in listOf<(SystemUse) -> Unit>({ it.home() }, { it.seen(setOf("home")) })) {
            val screen = FakeScreen(true, touchTakes = true)
            screen.onSleep = {
                home(screen.system)
                Thread.sleep(5_000)
            }
            val s = Held(screen)
            s.control.handle(ControlStart("s1", unlock = true))
            assertEquals(ControlEnded("s1", "taken_back"), s.next())
            assertTrue(screen.log.toString(), "hold true" !in screen.log && "system-use false" in screen.log)
        }
    }

    @Test
    fun homeBetweenTwoActionsIsHeardThoughClarksAppCoversIt() {
        var back = 0
        val use = SystemUse({ 10_000 }, touchTakes = true)
        use.watch({ back++ }, emptySet())
        use.own {} // an action, and the next one within its settle
        use.seen(setOf("home"))
        use.own { use.seen(emptySet()) } // Clark's app opens over the home screen: no window tells of it any more
        assertEquals(0, back)
        use.own { use.home() }
        assertEquals(1, back)
    }

    @Test
    fun whatOpensSoonAfterClarksActIsClarks() {
        var now = 0L
        val use = SystemUse({ now }, touchTakes = true)
        assertTrue("nothing done yet", !use.opens())
        use.own { assertTrue(use.opens()) }
        use.watch(null, emptySet()) // the session's end hides nothing: the app may still be on its way
        now = OWN_OPENS_MS - 1
        assertTrue("a slow watch opens it long after the tap", use.opens() && use.owner())
        now = OWN_OPENS_MS
        assertTrue(!use.opens())
        use.lighting() // what waited for a lit watch comes by Clark's hand
        assertTrue(use.opens())
        now += OWN_OPENS_MS
        assertTrue(!use.opens())
    }

    @Test
    fun clarksOwnHomeKeyIsNotTheOwners() {
        var back = 0
        var now = 10_000L
        val use = SystemUse({ now }, touchTakes = true)
        use.watch({ back++ }, emptySet())
        use.own(setOf("home"), homeKey = true) {}
        use.home() // its broadcast, a little late
        assertEquals(0, back)
        use.home() // the owner's, right after it
        assertEquals(1, back)
        use.own(setOf("home"), homeKey = true) {} // one that brings no broadcast
        now += OWN_SETTLE_MS
        use.home()
        assertEquals(2, back)
    }

    @Test
    fun lightingTheWatchIsNotTheOwnersHome() {
        var back = 0
        var now = 10_000L
        val use = SystemUse({ now }, touchTakes = true)
        use.watch({ back++ }, emptySet()) // dark: no window yet
        use.lighting()
        use.seen(setOf("home"))
        use.seen(emptySet()) // WakeActivity over the watch face...
        use.seen(setOf("home")) // ...and gone
        now += LIGHT_MS
        use.seen(setOf("home"))
        assertEquals(0, back)
        use.seen(emptySet())
        use.seen(setOf("home"))
        assertEquals(1, back)
    }

    @Test
    fun aWatchGoneDarkIsNotLitAgain() {
        val s = Held(FakeScreen(true, touchTakes = true))
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "ok"), s.next())
        s.screen.off!!()
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertTrue("wake" !in s.screen.log)
    }

    @Test
    fun noPipComesBackAfterAnyTakeBack() { // one that did not come through the screen too: a step refused by `barred`
        var why: String? = null
        val s = Held(FakeScreen(true, listOf(800, 0, 1000, 100), listOf(1000, 0, 1200, 100)), barred = { why })
        s.control.handle(ControlStart("s1", unlock = true))
        assertEquals(ControlReady("s1", "ok"), s.next())
        why = "locked"
        s.control.handle(Act(1, listOf(Action("click_at", x = 1, y = 2))))
        assertEquals(ControlEnded("s1", "taken_back"), s.next())
        assertEquals(1, s.screen.log.count { it.startsWith("swipe") }) // the stash only
        assertTrue("the phone's hold goes with the release", "let go" !in s.screen.log)
    }
}
