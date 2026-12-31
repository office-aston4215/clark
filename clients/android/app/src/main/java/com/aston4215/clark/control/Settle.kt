package com.aston4215.clark.control

/** settle.py: after an action wait until the screen has been quiet this long, or give up at the maximum. */
const val SETTLE_QUIET_MS = 150L
const val SETTLE_MAX_MS = 1000L
/** Before a batch's observation. */
const val SETTLE_FINAL_QUIET_MS = 300L
const val SETTLE_FINAL_MAX_MS = 2000L
private const val POLL_MS = 10L

/**
 * Fed by the service's own accessibility events (`event`); `wait` is True when `quietMs` passed without one, False when
 * it gave up after `maxMs`. `enabled = false` (no service behind it) never waits.
 */
class Settle(
    private val clock: () -> Long = { System.nanoTime() / 1_000_000 },
    private val sleep: (Long) -> Unit = Thread::sleep,
    private val enabled: Boolean = true,
) {
    @Volatile private var last = Long.MIN_VALUE

    /** The screen changed just now (any thread). */
    fun event() {
        last = clock()
    }

    fun wait(quietMs: Long, maxMs: Long): Boolean {
        if (!enabled) return true
        val start = clock()
        while (true) {
            val now = clock()
            if (now - maxOf(last, start) >= quietMs) return true
            if (now - start >= maxMs) return false
            sleep(POLL_MS)
        }
    }

    companion object {
        val NONE = Settle(enabled = false)
    }
}

/** act.py `CHANGES_SCREEN` without the window ops, which Android refuses: every op but look, wait and wait_text. */
val CHANGES_SCREEN =
    setOf(
        "click",
        "double_click",
        "right_click",
        "set_text",
        "toggle",
        "expand",
        "select",
        "scroll",
        "type",
        "key",
        "click_at",
        "drag",
        "open_app",
        "back",
        "home",
        "open_link",
        "long_press",
        "keypad",
    )
