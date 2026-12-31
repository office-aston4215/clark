package com.aston4215.clark.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue

/**
 * A value edited here and written whole: each change builds on the last one made here. An arriving view is taken over
 * only while no write is on its way, since it may be older than that write.
 */
internal class Draft<T>(private var saved: T) {
    var shown by mutableStateOf(saved)
        private set

    private var pending by mutableIntStateOf(0)
    /** A write is on its way: [shown] is a wish until it is answered. */
    val saving
        get() = pending > 0

    private var refused = false

    fun view(value: T) {
        saved = value
        if (pending == 0) shown = value
    }

    fun write(value: T) {
        shown = value
        pending++
    }

    /** One write was answered; after a refusal the view's value comes back once none is left. */
    fun done(ok: Boolean) {
        refused = refused || !ok
        if (--pending > 0) return
        if (refused) shown = saved
        refused = false
    }
}
