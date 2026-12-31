package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import com.sun.jna.Native
import com.sun.jna.platform.win32.User32
import com.sun.jna.platform.win32.WinDef.HWND
import com.sun.jna.platform.win32.WinDef.POINT
import com.sun.jna.platform.win32.WinDef.RECT
import com.sun.jna.platform.win32.WinUser
import com.sun.jna.ptr.IntByReference
import java.awt.Rectangle
import java.awt.geom.Area
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.withContext

/** Pixels at [window]'s edges that do not count as in view: other windows' thin borders and rounded corners. */
private const val SLACK = 8

/** The windows [above] together leave nothing of [window] in view. */
internal fun covered(window: Rectangle, above: List<Rectangle>): Boolean {
    val left = Area(Rectangle(window).apply { grow(-SLACK, -SLACK) })
    for (r in above) left.subtract(Area(r))
    return left.isEmpty
}

private const val DWMWA_EXTENDED_FRAME_BOUNDS = 9 // without the invisible resize borders GetWindowRect counts
private const val DWMWA_CLOAKED = 14 // "visible" but not drawn: another virtual desktop, a suspended Store app
private const val SEE_THROUGH = 0x00080000 or 0x00000020 // WS_EX_LAYERED, WS_EX_TRANSPARENT

private fun cloaked(h: HWND) =
    IntByReference().let { Dwm.api.DwmGetWindowAttribute(h, DWMWA_CLOAKED, it, 4) == 0 && it.value != 0 }

/** [h] is on another virtual desktop, or wholly behind other programs' windows. Windows does not say so itself. */
private fun covered(h: HWND): Boolean {
    if (cloaked(h)) return true
    val user = User32.INSTANCE
    val size = RECT().also { user.GetClientRect(h, it) }
    val at = POINT(0, 0).also { Win.user.ClientToScreen(h, it) }
    val above = mutableListOf<Rectangle>()
    user.EnumWindows(
        { w, _ -> // from the front to the back
            if (w == h) return@EnumWindows false
            if (
                user.IsWindowVisible(w) &&
                    user.GetWindowLong(w, WinUser.GWL_EXSTYLE) and SEE_THROUGH == 0 &&
                    !cloaked(w)
            ) {
                val r = RECT()
                if (Dwm.api.DwmGetWindowAttribute(w, DWMWA_EXTENDED_FRAME_BOUNDS, r, r.size()) == 0)
                    above += r.toRectangle()
            }
            true
        },
        null,
    )
    return covered(Rectangle(at.x, at.y, size.right, size.bottom), above)
}

/**
 * [window] is [open] but out of view behind others, looked up once a second while it is not the active one (that one is
 * in front).
 */
@Composable
fun rememberCovered(window: java.awt.Window, open: StateFlow<Boolean>): Boolean {
    var covered by remember { mutableStateOf(false) }
    val shown by open.collectAsState()
    val active by mainActive.collectAsState()
    val look = shown && !active
    LaunchedEffect(look) {
        while (look) {
            covered =
                withContext(Dispatchers.IO) {
                    runCatching { covered(HWND(Native.getWindowPointer(window))) }.getOrDefault(false)
                }
            delay(1000)
        }
    }
    return look && covered
}
