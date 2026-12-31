package com.aston4215.clark.control

// The phone unlock's waits (D-CP; the Prototype's measured values).
/** The bouncer is looked for this often after the dismissal request... */
internal const val BOUNCER_POLL_MS = 200L
/** ...for at most this long; none by then: nothing is touched. */
internal const val BOUNCER_WAIT_MS = 4000L
/** After each PIN digit. */
internal const val PIN_DIGIT_MS = 200L
/** Per cell of the pattern stroke. */
internal const val PATTERN_CELL_MS = 150L
/** At most this long for the keyguard to go after the entry; still locked: the try failed. */
internal const val UNLOCK_WAIT_MS = 3000L

/** The owner's lock-screen secret: `pin` digits, or `pattern` cells 1-9 row by row in drawing order. */
class Secret private constructor(val kind: String, val digits: String) {
    override fun toString() = "Secret($kind)" // never the digits

    companion object {
        /** The secret when `digits` is one of `kind`: a PIN of 4-16 digits, a pattern of 4-9 distinct cells 1-9. */
        fun of(kind: String, digits: String): Secret? =
            Secret(kind, digits).takeIf {
                when (kind) {
                    "pin" -> digits.length in 4..16 && digits.all { it in '0'..'9' }
                    "pattern" ->
                        digits.length in 4..9 && digits.all { it in '1'..'9' } && digits.toSet().size == digits.length
                    else -> false
                }
            }
    }
}

/**
 * The lock screen as the unlock uses it: `ControlService` for real, a fake in tests. `bouncer` reads the keyguard's
 * windows only (never sent anywhere); `press` clicks a node of that read.
 */
interface LockScreen {
    fun locked(): Boolean

    /** Wakes the screen and asks the keyguard to go (UnlockActivity), which brings up its bouncer. */
    fun dismiss()

    /** Takes UnlockActivity away if it is still up. */
    fun close()

    fun bouncer(): List<Raw>

    fun press(handle: Any?): Boolean

    /** One stroke through `points`, `ms` long. */
    fun draw(points: List<Pair<Int, Int>>, ms: Long): Boolean

    /** GLOBAL_ACTION_LOCK_SCREEN. */
    fun relock(): Boolean

    fun sleep(ms: Long)
}

sealed interface Bouncer

/** The keypad: digit to its key's handle, and the OK key's when the pad has one. */
class PinPad(val keys: Map<Char, Any?>, val ok: Any?) : Bouncer

/** The pattern's 9 cell centers, row by row. */
class PatternPad(val cells: List<Pair<Int, Int>>) : Bouncer

private val OK_NAMES = setOf("ok", "enter", "확인", "done", "완료")

private fun all(roots: List<Raw>): List<Raw> = roots.flatMap { listOf(it) + all(it.children) }

private fun center(r: List<Int>) = (r[0] + r[2]) / 2 to (r[1] + r[3]) / 2

/** A key named for `d`: "5", or "5 JKL" with its letters, never "56". */
private fun digitKey(r: Raw, d: Char) =
    "click" in r.actions &&
        r.name.trim().let { n ->
            n.firstOrNull() == d && (n.length == 1 || !n[1].isDigit())
        }

/**
 * What the keyguard asks for: a whole 0-9 keypad (one clickable key per digit), or one pattern view (class or view id
 * LockPatternView); null for anything else (a password, both, none yet), and then nothing is touched.
 */
fun bouncer(roots: List<Raw>): Bouncer? {
    val nodes = all(roots)
    val views = nodes.filter { r ->
        listOfNotNull(r.role, r.rid).any { it.contains("lockpatternview", ignoreCase = true) }
    }
    val keys = ('0'..'9').associateWith { d -> nodes.filter { digitKey(it, d) } }
    val pad = keys.values.all { it.size == 1 }
    return when {
        pad && views.isEmpty() ->
            PinPad(
                keys.mapValues { it.value.single().handle },
                nodes.singleOrNull { "click" in it.actions && it.name.trim().lowercase() in OK_NAMES }?.handle,
            )
        !pad && views.size == 1 -> PatternPad(cells(views.single()))
        else -> null
    }
}

/** The view's 9 children when it has exactly 9 with bounds, else a 3x3 grid on the largest square centered in it. */
private fun cells(view: Raw): List<Pair<Int, Int>> {
    val kids = view.children.filter { it.rect.size == 4 && it.rect[2] > it.rect[0] && it.rect[3] > it.rect[1] }
    if (kids.size == 9)
        return kids
            .sortedBy { it.rect[1] + it.rect[3] }
            .chunked(3)
            .flatMap { row -> row.sortedBy { it.rect[0] + it.rect[2] } }
            .map { center(it.rect) }
    val (l, t, r, b) = view.rect
    val side = minOf(r - l, b - t)
    val x0 = (l + r - side) / 2
    val y0 = (t + b - side) / 2
    return (0 until 9).map { c -> x0 + (2 * (c % 3) + 1) * side / 6 to y0 + (2 * (c / 3) + 1) * side / 6 }
}

/**
 * Clark's failed tries in a row after which only saving the secret again ends the pause (D-CP amended): the owner's
 * unlock may be a fingerprint or Smart Lock, which need not reset the system's own failed-try count.
 */
const val UNLOCK_FAILURES_MAX = 3 // owner set 3

/**
 * The phone unlock (D-CP): one try per lock. `unlock` answers `entered` or `already` (unlocked), `locked` (no secret,
 * no readable bouncer of the stored kind, the pause not writable: nothing touched) or `unlock_paused` (paused, or this
 * try failed: the secret is kept). The pause is on disk before the first touch and goes only when an unlock succeeds,
 * or at the owner's own unlock (`userPresent`) while fewer than UNLOCK_FAILURES_MAX tries failed in a row. Never logs
 * or returns digits, cells or coordinates. One instance per process: the USER_PRESENT receiver and the sessions share
 * it. `relock` locks the phone (a late success); `now` is a monotonic clock in ms.
 */
class Unlock(
    private val store: UnlockStore,
    private val relock: () -> Unit = {},
    private val now: () -> Long = { System.nanoTime() / 1_000_000 },
) {
    @Volatile private var trying = false // between the pause write and the end of the wait
    @Volatile private var failedAt: Long? = null // when the last try ended still locked

    /**
     * The last `unlock` touched the bouncer: if the phone is open at the session's end, Clark's entry opened it and it
     * is locked again, whatever `unlock` answered or threw. One session at a time reads it (`Control`).
     */
    @Volatile
    var entered = false
        private set

    /**
     * ACTION_USER_PRESENT. During Clark's try it is Clark's. Within UNLOCK_WAIT_MS after a failed try it may be Clark's
     * late success: the phone is locked again; the pause goes as for the owner (under UNLOCK_FAILURES_MAX), the count
     * stays (maybe the owner's fingerprint). Otherwise it is the owner's own unlock. Returns whether it was the
     * owner's: only that is the owner's input.
     */
    fun userPresent(): Boolean {
        if (trying) return false
        val late = failedAt?.let { now() - it <= UNLOCK_WAIT_MS } == true
        failedAt = null
        if (late) {
            runCatching(relock)
            runCatching {
                if (store.failures < UNLOCK_FAILURES_MAX) store.paused = false
            } // the same guard as the owner's
            return false
        }
        // an unreadable count keeps the pause
        runCatching { if (store.paused && store.failures < UNLOCK_FAILURES_MAX) store.paused = false }
        return true
    }

    fun state() = store.state()

    private fun succeeded() = runCatching {
        store.paused = false
        store.failures = 0
    } // a failed write keeps the pause

    /**
     * `entered` (Clark's entry opened it), `already` (open with nothing entered: a trusted state, a face, a swipe lock;
     * the owner may be there), `locked` or `unlock_paused`.
     */
    fun unlock(lock: LockScreen?): String {
        entered = false // first, so a session never reads an earlier one's
        lock ?: return "locked" // the control service is off
        val secret = store.load() ?: return "locked"
        if (store.paused) return "unlock_paused"
        try {
            lock.dismiss()
            repeat((BOUNCER_WAIT_MS / BOUNCER_POLL_MS).toInt()) {
                lock.sleep(BOUNCER_POLL_MS)
                if (!lock.locked()) return ok() // nothing to enter: a swipe lock, a trusted state, a face
                val seen = bouncer(lock.bouncer()) ?: return@repeat
                return enterOnce(lock, secret, seen)
            }
            return "locked"
        } catch (e: InterruptedException) { // the session ended mid-way
            Thread.currentThread().interrupt()
            return if (!lock.locked()) ok() else if (trying) "unlock_paused" else "locked"
        } finally {
            if (trying && runCatching(lock::locked).getOrDefault(true)) failedAt = now()
            trying = false
            lock.close()
        }
    }

    private fun ok(): String {
        if (trying) succeeded() // only an entry that opened it proves the secret: an early ok leaves the count
        return if (trying) "entered" else "already"
    }

    /** Enters `secret` once when the bouncer is its kind, then waits for the keyguard to go. */
    private fun enterOnce(lock: LockScreen, secret: Secret, seen: Bouncer): String {
        val pin = seen is PinPad && secret.kind == "pin"
        if (!pin && !(seen is PatternPad && secret.kind == "pattern")) return "locked" // never into the other kind
        // The pause and the count on disk before the first touch: a process dying mid-entry leaves it paused.
        try {
            store.paused = true
            store.failures += 1
        } catch (e: Exception) {
            return "locked"
        }
        trying = true
        entered = true
        if (seen is PinPad) {
            for (d in secret.digits) {
                lock.press(seen.keys.getValue(d))
                lock.sleep(PIN_DIGIT_MS)
            }
            seen.ok?.let(lock::press)
        } else if (seen is PatternPad) {
            lock.draw(secret.digits.map { seen.cells[it - '1'] }, PATTERN_CELL_MS * secret.digits.length)
        }
        repeat((UNLOCK_WAIT_MS / BOUNCER_POLL_MS).toInt()) {
            if (!lock.locked()) return ok()
            lock.sleep(BOUNCER_POLL_MS)
        }
        return if (lock.locked()) "unlock_paused" else ok()
    }
}
