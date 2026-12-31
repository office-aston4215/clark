package com.aston4215.clark.control

/** After the drag to the edge, the system's stash animation is given this long before the PIP is read again. */
const val PIP_SETTLE_MS = 500L

/**
 * Stashes the picture-in-picture window: its center is dragged to the nearest side edge, where the system stashes it;
 * one still mostly on screen after that is closed. Returns the drag that brings it back (x, y, x2, y2), null when there
 * is nothing to restore.
 */
fun stash(s: Screen): List<Int>? {
    val pip = s.pip() ?: return null
    val (width, _) = s.size()
    val (x, y) = (pip[0] + pip[2]) / 2 to (pip[1] + pip[3]) / 2
    s.swipe(x, y, if (x < width - x) 0 else width - 1, y) // a gesture's path is never negative
    s.sleep(PIP_SETTLE_MS)
    val now = s.pip() ?: return null
    val (left, right) = maxOf(now[0], 0) to minOf(now[2], width)
    if ((right - left) * 2 > now[2] - now[0]) {
        s.closePip()
        return null
    }
    return listOf((left + right) / 2, (now[1] + now[3]) / 2, x, y) // from its visible part to where it was
}

fun restore(s: Screen, back: List<Int>) {
    s.swipe(back[0], back[1], back[2], back[3])
}
