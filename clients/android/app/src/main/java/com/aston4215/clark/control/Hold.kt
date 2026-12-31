package com.aston4215.clark.control

import com.aston4215.clark.NOTICE_SECONDS

/**
 * What a session shows and moves on the phone around Clark's actions: `ControlService` for real, a fake in tests.
 * Overlay calls are no-ops when there is nothing to add or take away.
 */
interface Screen {
    /** A watch: no side key, a touch or Home takes it back, and a dark one stays dark. */
    val isWatch: Boolean

    /** Screen on and unlocked (D-J); after Clark's own unlock only with the owner's input recent. */
    fun inUse(clarksUnlock: Boolean = false): Boolean

    /**
     * The notice card "Clark will take control in 3 s" and [purpose], what for (Notice.kt, board A-36); [onStop]: its
     * Stop, which only the watch's has.
     */
    fun notice(shown: Boolean, purpose: String? = null, onStop: (() -> Unit)? = null)

    /**
     * The input hold: a full-screen touchable overlay that swallows the owner's touches, and on a phone the touch lock,
     * which also keeps the system's own gestures from them. Returns whether that lock is in force.
     */
    fun hold(shown: Boolean): Boolean

    /**
     * The hold overlay's touchability: off only while Clark's own gesture runs (`passing`); under the touch lock always
     * off.
     */
    fun touchable(on: Boolean)

    /** Takes the hold away without waiting for it, so that the owner's next touch reaches what is below; any thread. */
    fun letGo()

    /** The in-control border (Border.kt, D-CV). */
    fun border(shown: Boolean)

    /** `run` at every screen-off from now on; null stops watching. */
    fun onScreenOff(run: (() -> Unit)?)

    /** `run` at the owner's every system navigation or status bar use from now on (SystemUse); null stops watching. */
    fun onSystemUse(run: (() -> Unit)?)

    /** Turns the screen on at once (WakeActivity). */
    fun wake()

    /** The picture-in-picture window's bounds (left, top, right, bottom), null without one. */
    fun pip(): List<Int>?

    /** Closes the picture-in-picture window. */
    fun closePip(): Boolean

    /** The screen's width and height in pixels. */
    fun size(): Pair<Int, Int>

    fun swipe(x: Int, y: Int, x2: Int, y2: Int): Boolean

    fun sleep(ms: Long)
}

/**
 * Runs an injected gesture with the hold overlay not touchable, so it reaches the app below; held again after it (an
 * owner touch in that window of tens of milliseconds can pass). `cancel` when the session's end cuts the wait short:
 * the gesture itself would go on for its whole time.
 */
fun <T> passing(screen: Screen, cancel: () -> Unit = {}, gesture: () -> T): T {
    screen.touchable(false)
    try {
        return gesture()
    } catch (e: InterruptedException) {
        runCatching(cancel)
        throw e
    } finally {
        screen.touchable(true)
    }
}

/** After each of Clark's own actions, a home screen or shade it did not open is held pending this long (SystemUse). */
const val OWN_SETTLE_MS = 1000L

/**
 * An app may come up this long after Clark's tap on it: a watch is slow, and OWN_SETTLE_MS is for a window that is
 * there.
 */
const val OWN_OPENS_MS = 3000L

/** WakeActivity comes and goes within this once a dark watch is lit (its own limit is 1 s after it is up). */
const val LIGHT_MS = 3000L

/**
 * The owner's system navigation or status bar use while Clark holds the device, which the hold's overlay cannot block:
 * a take-back on a watch, and on a phone only while its touch lock is not in force. The signs:
 * - the home screen (its recents too) or the notification shade newly shown ("home", "shade" in `seen`). During one of
 *   Clark's own actions and OWN_SETTLE_MS after it, one that action does not expect is kept pending, not taken as the
 *   new normal: still shown once the settle is over (`seen` again, `later` asks for that), it is a take-back;
 * - a touch on the hold that the system cancelled because it took the touch for its own gesture (back, home, recents,
 *   the shade). Clark's gestures pass a hold that is not touchable, so a cancelled touch that the hold received from
 *   its down on is the owner's, at any time; one during which the hold's touchability flipped (`flipped`) is not
 *   counted. With `touchTakes` (the watch, which has no side key to take it back with) every touch of the owner is one:
 *   on the hold (`down`), and during Clark's own gesture, which the system cancels for it (`cut`). There Home is also
 *   heard as the system's own word (`home`), at any time: a window tells of it only until Clark's next app covers it.
 *   `watch`, `seen`, `home`, `down`, `up`, `cancelled`, `cut` and `flipped` run on the main thread; `own` and
 *   `lighting` on the session's.
 */
class SystemUse(
    private val now: () -> Long,
    private val later: (Long) -> Unit = {},
    private val touchTakes: Boolean = false,
) {
    private var run: (() -> Unit)? = null
    private var shown = emptySet<String>()
    private var pending = emptySet<String>()
    private var expected = emptySet<String>()
    private var acting = 0
    private var settled = 0L
    private var ownHome = false // Clark pressed Home, and the system's word of it has not come yet
    private var openedBy = Long.MIN_VALUE // until then what opens may be Clark's (`opens`); the session's end leaves it
    private var lit = 0L // until then the windows are Clark's lighting of the watch
    private var flips = 0
    private var downAt: Int? = null // `flips` at the touch's down; null without a touch
    private var through = false // the hold lets Clark's gesture through: a touch it still gets may be that gesture

    val watching
        @Synchronized get() = run != null

    /** `shown`: what the system shows as the watch starts, so a home screen already up is no change. */
    @Synchronized
    fun watch(run: (() -> Unit)?, shown: Set<String>) {
        this.run = run
        this.shown = shown
        pending = emptySet()
        expected = emptySet()
        downAt = null
        through = false
        ownHome = false
        lit = 0
    }

    /** Clark lights a dark watch: its watch face comes, goes under WakeActivity and comes again, by no one's hand. */
    @Synchronized
    fun lighting() {
        lit = now() + LIGHT_MS
        openedBy = now() + OWN_OPENS_MS
    }

    /**
     * One of Clark's actions; `expect`: what it opens itself ("home" for its home, "shade" for its notifications);
     * `homeKey`: it presses Home, which the system tells as the owner's (`home`).
     */
    fun <T> own(expect: Set<String> = emptySet(), homeKey: Boolean = false, block: () -> T): T {
        synchronized(this) {
            acting++
            if (homeKey) ownHome = true
            expected = expect // this action's only: an earlier one's is not carried on
        }
        try {
            return block()
        } finally {
            synchronized(this) {
                settled = now() + OWN_SETTLE_MS
                openedBy = now() + OWN_OPENS_MS
                acting--
            }
            later(OWN_SETTLE_MS)
        }
    }

    /** What opens now may be Clark's doing (OWN_OPENS_MS), also after its session ended. */
    @Synchronized fun opens() = acting > 0 || now() < openedBy

    /** No action of Clark's runs or has just ended: an input event now is the owner's. */
    @Synchronized fun owner() = acting == 0 && now() >= settled

    /** Calls the watcher outside the lock: it takes Control's. */
    private fun fire(hit: Boolean) {
        if (hit) synchronized(this) { run }?.invoke()
    }

    fun seen(now: Set<String>) =
        fire(
            synchronized(this) {
                val new = now - shown
                shown = now
                if (lighting) {
                    false
                } else if (owner()) {
                    val hit = new.isNotEmpty() || (pending intersect now).isNotEmpty()
                    pending = emptySet()
                    expected = emptySet()
                    hit
                } else {
                    pending = (pending + (new - expected)) intersect now
                    expected = expected - new // used once
                    false
                }
            }
        )

    private val lighting
        get() = now() < lit

    /** The system says Home was pressed. */
    fun home() =
        fire(
            synchronized(this) {
                val clarks = ownHome && !owner()
                ownHome = false // one press, one word
                !clarks
            }
        )

    // `fire` runs outside the lock
    fun down() =
        fire(
            synchronized(this) {
                downAt = flips
                touchTakes && !through
            }
        )

    /** The system cancelled Clark's gesture: a real touch does that (AOSP MotionEventInjector.onMotionEvent). */
    fun cut() = fire(touchTakes)

    @Synchronized
    fun up() {
        downAt = null
    }

    fun cancelled() = fire(synchronized(this) { (downAt == flips).also { downAt = null } })

    @Synchronized
    fun flipped(through: Boolean = false) {
        flips++
        this.through = through
    }
}

/** The in-control border could not be shown: `take` throws it, the session is refused `no_border`. */
class NoBorder : RuntimeException("the control border could not be shown")

/**
 * `Control`'s take and release (control.py's order on Windows): the side key's screen-off becomes a take-back from the
 * start; the notice when the phone is in use; PIP stashed; input held, and without the touch lock the owner's system
 * use a take-back from then on (on a watch from before the notice); the border. `release` undoes each step on every
 * exit and never throws; the PIP comes back only to a phone in use that was not taken back. `take` runs on the
 * session's worker, so the session's end interrupts the notice wait.
 */
class Takeover(
    private val screen: () -> Screen?,
    private val log: (String) -> Unit = {},
    private val takeBack: () -> Unit,
) {
    @Volatile private var held: Screen? = null // the service taken, kept for release: it may have unbound meanwhile
    private var back: List<Int>? = null // the drag that brings a stashed PIP back
    @Volatile private var takenBack = false // set on the main thread by the owner's use of the screen

    private fun gaveBack() {
        takenBack = true
        takeBack()
    }

    /** The side key's screen-off is a take-back from here on: before the unlock too (`Control` calls it first). */
    fun watch() {
        val s = screen() ?: throw IllegalStateException("the control service stopped")
        held = s
        back = null
        takenBack = false
        s.onScreenOff { // the owner has the phone back, and its screen on again; a watch they covered stays dark
            gaveBack()
            if (!s.isWatch)
                runCatching(s::wake).onFailure {
                    log("control: the screen could not be turned on: ${it::class.simpleName}")
                }
        }
    }

    /**
     * `notice` false: Clark unlocked the phone itself, so it was not in use (D-J) though it is on and unlocked now,
     * unless the owner's input is recent (a retry right after they took it back or locked it).
     */
    fun take(notice: Boolean = true, purpose: String? = null) {
        val s = held ?: throw IllegalStateException("watch first")
        if (s.isWatch) s.onSystemUse(::gaveBack) // Home during the notice too; nothing was unlocked before it
        if (s.inUse(clarksUnlock = !notice)) {
            try { // the notice too: an end while it is being shown must not leave it up
                s.notice(true, purpose, ::gaveBack)
                s.sleep(NOTICE_SECONDS * 1000L)
            } finally {
                s.notice(false)
            }
        }
        back = stash(s)
        val locked = s.hold(true)
        // Under the touch lock no touch of the owner's does anything: only the side key takes the phone back. Without
        // it,
        // from the hold on, not before: the unlock's own window changes are not the owner's. As the side key, with the
        // screen still on.
        if (!s.isWatch && !locked) s.onSystemUse(::gaveBack)
        // no session without its border: `Control` releases, then answers no_border
        try {
            s.border(true)
        } catch (e: Exception) {
            log("control: the border could not be shown: ${e::class.simpleName}")
            throw NoBorder()
        }
    }

    /** A take-back, before the releases: on a watch the first touch after it must answer the call it came for. */
    fun letGo() {
        held?.takeIf { it.isWatch }?.letGo()
    }

    /** `taken`: the session ended as a take-back, also one that did not come through the screen. */
    fun release(taken: Boolean = false) {
        val s = held ?: return
        if (taken) takenBack = true
        held = null
        val pip = back.also { back = null }
        for ((name, step) in
            listOf<Pair<String, () -> Unit>>(
                "screen-off" to { s.onScreenOff(null) },
                "system use" to { s.onSystemUse(null) },
                "hold" to { s.hold(false) },
                "border" to { s.border(false) },
                // Never a drag into the owner's hands or onto the lock screen: after a take-back, or with the screen
                // off
                // or locked, the owner brings the PIP back by hand.
                "pip" to { if (pip != null && !takenBack && s.inUse()) restore(s, pip) },
            )) runCatching(step).onFailure { log("control: releasing the $name failed: ${it::class.simpleName}") }
    }
}
