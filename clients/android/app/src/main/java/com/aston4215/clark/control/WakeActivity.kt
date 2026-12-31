package com.aston4215.clark.control

import android.app.Activity

/** A WakeActivity that never gets its window's focus finishes this long after it resumed. */
const val WAKE_FINISH_MS = 1000L

/**
 * Turns the screen on at once after the side key took the phone back: `showWhenLocked` and `turnScreenOn` in the
 * manifest, a translucent window with nothing in it, gone as soon as it has the screen, or WAKE_FINISH_MS after it
 * resumed without it, so it never sits invisible over the owner's touches. A lock that came with the screen-off stays
 * (Samsung's "lock instantly with side button").
 */
class WakeActivity : Activity() {
    override fun onResume() {
        super.onResume()
        window.decorView.postDelayed(::finish, WAKE_FINISH_MS)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) finish()
    }
}
