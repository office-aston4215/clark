package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.unit.IntRect
import com.aston4215.clark.ui.Motion
import com.sun.jna.Native
import com.sun.jna.Pointer
import com.sun.jna.platform.win32.Shell32
import com.sun.jna.platform.win32.ShellAPI
import com.sun.jna.platform.win32.User32
import com.sun.jna.platform.win32.WinDef.DWORD
import com.sun.jna.platform.win32.WinDef.HWND
import com.sun.jna.platform.win32.WinDef.LPARAM
import com.sun.jna.platform.win32.WinDef.LRESULT
import com.sun.jna.platform.win32.WinDef.POINT
import com.sun.jna.platform.win32.WinDef.RECT
import com.sun.jna.platform.win32.WinDef.UINT
import com.sun.jna.platform.win32.WinDef.WPARAM
import com.sun.jna.platform.win32.WinUser
import com.sun.jna.platform.win32.Wtsapi32
import com.sun.jna.ptr.IntByReference
import com.sun.jna.win32.StdCallLibrary
import com.sun.jna.win32.W32APIOptions
import java.awt.Rectangle
import java.util.concurrent.ConcurrentHashMap
import javax.swing.SwingUtilities

const val HTCLIENT = 1
const val HTCAPTION = 2
const val HTMAXBUTTON = 9
const val HTLEFT = 10
const val HTRIGHT = 11
const val HTTOP = 12
const val HTTOPLEFT = 13
const val HTTOPRIGHT = 14
const val HTBOTTOM = 15
const val HTBOTTOMLEFT = 16
const val HTBOTTOMRIGHT = 17

/**
 * What the pointer at ([x], [y]) in the client area ([width] x [height] pixels) is on: a resize edge [edge] pixels deep
 * (not when [maximized]), the maximize button (Snap Layouts), a drag area (the caption), else the client.
 */
fun hitTest(
    x: Int,
    y: Int,
    width: Int,
    height: Int,
    edge: Int,
    maximized: Boolean,
    drag: Collection<IntRect>,
    maxButton: IntRect?,
): Int {
    if (!maximized) {
        val left = x < edge
        val right = x >= width - edge
        val top = y < edge
        val bottom = y >= height - edge
        when {
            top && left -> return HTTOPLEFT
            top && right -> return HTTOPRIGHT
            bottom && left -> return HTBOTTOMLEFT
            bottom && right -> return HTBOTTOMRIGHT
            left -> return HTLEFT
            right -> return HTRIGHT
            top -> return HTTOP
            bottom -> return HTBOTTOM
        }
    }
    fun IntRect.has() = x >= left && x < right && y >= top && y < bottom
    return when {
        maxButton?.has() == true -> HTMAXBUTTON
        drag.any { it.has() } -> HTCAPTION
        else -> HTCLIENT
    }
}

/**
 * A maximized window's client area: its monitor's [work] area, less 2 px at each edge an auto-hide taskbar comes from
 * (it shows again only where the window leaves the edge free). [hides]: left, top, right, bottom (ABE_* order).
 */
fun maximizedClient(work: IntRect, hides: (Int) -> Boolean): IntRect =
    IntRect(
        work.left + if (hides(0)) 2 else 0,
        work.top + if (hides(1)) 2 else 0,
        work.right - if (hides(2)) 2 else 0,
        work.bottom - if (hides(3)) 2 else 0,
    )

/** The screen [window] is on, as Windows picks it (the largest overlap), among [screens]; -1 when it is on none. */
fun monitorFor(window: Rectangle, screens: List<Rectangle>): Int {
    var best = -1
    var area = 0L
    screens.forEachIndexed { i, s ->
        val o = window.intersection(s)
        val a = if (o.isEmpty) 0L else o.width.toLong() * o.height
        if (a > area) {
            best = i
            area = a
        }
    }
    return best
}

internal interface Win : StdCallLibrary {
    fun IsZoomed(hwnd: HWND): Boolean

    fun GetDpiForWindow(hwnd: HWND): Int

    fun ScreenToClient(hwnd: HWND, point: POINT): Boolean

    fun ClientToScreen(hwnd: HWND, point: POINT): Boolean

    fun SystemParametersInfoW(action: Int, param: Int, value: IntByReference, winIni: Int): Boolean

    companion object {
        val user: Win = Native.load("user32", Win::class.java, W32APIOptions.DEFAULT_OPTIONS)
    }
}

internal interface Dwm : StdCallLibrary {
    fun DwmExtendFrameIntoClientArea(hwnd: HWND, margins: IntArray): Int

    fun DwmSetWindowAttribute(hwnd: HWND, attribute: Int, value: IntByReference, size: Int): Int

    fun DwmGetWindowAttribute(hwnd: HWND, attribute: Int, value: IntByReference, size: Int): Int

    fun DwmGetWindowAttribute(hwnd: HWND, attribute: Int, value: RECT, size: Int): Int

    companion object {
        val api: Dwm = Native.load("dwmapi", Dwm::class.java)
    }
}

private const val WM_SIZE = 0x0005
private const val WM_DESTROY = 0x0002
private const val WM_SETTINGCHANGE = 0x001A
private const val WM_GETMINMAXINFO = 0x0024
private const val WM_DISPLAYCHANGE = 0x007E
private const val WM_NCCALCSIZE = 0x0083
private const val WM_NCHITTEST = 0x0084
private const val WM_NCLBUTTONDOWN = 0x00A1
private const val WM_NCLBUTTONUP = 0x00A2
private const val WM_NCLBUTTONDBLCLK = 0x00A3
private const val WM_POWERBROADCAST = 0x0218
private const val WM_WTSSESSION_CHANGE = 0x02B1
private const val WM_NCMOUSELEAVE = 0x02A2
private const val PBT_APMRESUMEAUTOMATIC = 0x12
private const val WTS_SESSION_LOCK = 0x7
private const val WTS_SESSION_UNLOCK = 0x8
private const val SPI_GETCLIENTAREAANIMATION = 0x1042
private const val ABM_GETAUTOHIDEBAREX = 0xB
private const val FRAME_STYLES =
    0x00C00000 or
        0x00040000 or
        0x00080000 or
        0x00020000 or
        0x00010000 // CAPTION THICKFRAME SYSMENU MINIMIZEBOX MAXIMIZEBOX

/**
 * The main window's procedure (prototype `WindowFrame.cs`): the undecorated AWT window gets a native frame with no
 * visible non-client area, so Windows maximizes, snaps, double-clicks the caption and shows Snap Layouts over the app's
 * maximize button. Drag areas and the maximize button report their bounds in client pixels ([drag], [maxButton]);
 * [onWake] runs on the EDT after a display change, resume and unlock (not a DPI change: moving to a monitor of another
 * scale leaves the socket as it was).
 */
class WindowFrame(private val window: java.awt.Window, private val onWake: () -> Unit) {
    val maximized = mutableStateOf(false)
    /** The computer is locked: nobody sees the window. */
    val locked = mutableStateOf(false)
    /** The pointer is on the maximize button: Windows owns the mouse there, so the app draws the hover from this. */
    val maxHover = mutableStateOf(false)
    val drag = ConcurrentHashMap<Any, IntRect>()
    @Volatile var maxButton: IntRect? = null

    private var hwnd: HWND? = null
    private var old: Pointer? = null
    private val proc = WinUser.WindowProc { h, msg, w, l ->
        runCatching { handle(h, msg, w, l) }.getOrElse { pass(h, msg, w, l) }
    } // strong: Windows holds only its address

    /** Subclasses the window once it is shown (it has no HWND before), then maximizes it natively. */
    fun attach() {
        if (!System.getProperty("os.name").startsWith("Windows")) return
        if (window.isShowing) install()
        else
            window.addWindowListener(
                object : java.awt.event.WindowAdapter() {
                    override fun windowOpened(e: java.awt.event.WindowEvent) {
                        window.removeWindowListener(this)
                        install()
                    }
                }
            )
    }

    private fun install() {
        val h = HWND(Native.getWindowPointer(window))
        hwnd = h
        val user = User32.INSTANCE
        old = user.SetWindowLongPtr(h, WinUser.GWL_WNDPROC, com.sun.jna.CallbackReference.getFunctionPointer(proc))
        val style = user.GetWindowLongPtr(h, WinUser.GWL_STYLE).toLong()
        user.SetWindowLongPtr(h, WinUser.GWL_STYLE, Pointer.createConstant(style or FRAME_STYLES.toLong()))
        user.SetWindowPos(
            h,
            null,
            0,
            0,
            0,
            0,
            0x0020 or 0x0001 or 0x0002 or 0x0004 or 0x0010,
        ) // FRAMECHANGED NOSIZE NOMOVE NOZORDER NOACTIVATE
        runCatching { // the shadow, the dark frame and Windows 11's 1 px line in the app's colour
            Dwm.api.DwmExtendFrameIntoClientArea(h, intArrayOf(0, 0, 0, 1))
            Dwm.api.DwmSetWindowAttribute(h, 20, IntByReference(1), 4)
            Dwm.api.DwmSetWindowAttribute(h, 34, IntByReference(0x2E2E2E), 4)
        }
        Wtsapi32.INSTANCE.WTSRegisterSessionNotification(h, Wtsapi32.NOTIFY_FOR_THIS_SESSION)
        readMotion()
        user.ShowWindow(h, WinUser.SW_MAXIMIZE)
    }

    fun toggleMaximize() {
        val h = hwnd ?: return
        User32.INSTANCE.ShowWindow(h, if (Win.user.IsZoomed(h)) WinUser.SW_RESTORE else WinUser.SW_MAXIMIZE)
    }

    private fun pass(h: HWND, msg: Int, w: WPARAM, l: LPARAM): LRESULT =
        User32.INSTANCE.CallWindowProc(old, h, msg, w, l)

    private fun handle(h: HWND, msg: Int, w: WPARAM, l: LPARAM): LRESULT {
        val wp = w.toLong()
        when (msg) {
            WM_NCCALCSIZE -> { // the client is the whole window; maximized, its monitor's work area
                if (Win.user.IsZoomed(h)) {
                    val p =
                        Pointer(l.toLong()) // rgrc[0] (wParam TRUE) or the RECT itself: the window's proposed bounds
                    val proposed =
                        RECT().apply {
                            left = p.getInt(0)
                            top = p.getInt(4)
                            right = p.getInt(8)
                            bottom = p.getInt(12)
                        }
                    val monitor =
                        User32.INSTANCE.MonitorFromRect(
                            proposed,
                            WinUser.MONITOR_DEFAULTTONEAREST,
                        ) // where it goes, not the primary
                    val info = WinUser.MONITORINFO()
                    if (User32.INSTANCE.GetMonitorInfo(monitor, info).booleanValue()) {
                        val work = info.rcWork.let { IntRect(it.left, it.top, it.right, it.bottom) }
                        val r = maximizedClient(work) { edge -> autoHides(edge, info.rcMonitor) }
                        p.setInt(0, r.left)
                        p.setInt(4, r.top)
                        p.setInt(8, r.right)
                        p.setInt(12, r.bottom)
                    }
                }
                return LRESULT(0)
            }
            WM_NCHITTEST -> {
                val at = POINT(l.toLong().toInt().toShort().toInt(), (l.toLong() shr 16).toInt().toShort().toInt())
                Win.user.ScreenToClient(h, at)
                val size = RECT().also { User32.INSTANCE.GetClientRect(h, it) }
                val edge = 6 * Win.user.GetDpiForWindow(h) / 96
                val hit =
                    hitTest(at.x, at.y, size.right, size.bottom, edge, Win.user.IsZoomed(h), drag.values, maxButton)
                hover(hit == HTMAXBUTTON)
                return LRESULT(hit.toLong())
            }
            WM_NCLBUTTONDOWN,
            WM_NCLBUTTONDBLCLK -> if (wp == HTMAXBUTTON.toLong()) return LRESULT(0) // Windows would draw its own button
            WM_NCLBUTTONUP ->
                if (wp == HTMAXBUTTON.toLong()) {
                    hover(false)
                    toggleMaximize()
                    return LRESULT(0)
                }
            WM_NCMOUSELEAVE -> hover(false)
            WM_GETMINMAXINFO -> {
                val r = pass(h, msg, w, l)
                val p = Pointer(l.toLong())
                val dpi = Win.user.GetDpiForWindow(h)
                p.setInt(24, maxOf(p.getInt(24), 640 * dpi / 96)) // ptMinTrackSize
                p.setInt(28, maxOf(p.getInt(28), 520 * dpi / 96))
                return r
            }
            WM_SIZE ->
                when (wp) {
                    2L -> edt { maximized.value = true }
                    0L -> edt { maximized.value = false }
                }
            WM_SETTINGCHANGE -> readMotion()
            WM_DISPLAYCHANGE -> edt(onWake)
            WM_POWERBROADCAST -> if (wp == PBT_APMRESUMEAUTOMATIC.toLong()) edt(onWake)
            WM_WTSSESSION_CHANGE ->
                when (wp) {
                    WTS_SESSION_LOCK.toLong() -> edt { locked.value = true }
                    WTS_SESSION_UNLOCK.toLong() ->
                        edt {
                            locked.value = false
                            onWake()
                        }
                }
            WM_DESTROY -> Wtsapi32.INSTANCE.WTSUnRegisterSessionNotification(h)
        }
        return pass(h, msg, w, l)
    }

    private fun autoHides(edge: Int, monitor: RECT): Boolean {
        val bar =
            ShellAPI.APPBARDATA().apply {
                cbSize = DWORD(size().toLong())
                uEdge = UINT(edge.toLong())
                rc = monitor
            }
        return Shell32.INSTANCE.SHAppBarMessage(DWORD(ABM_GETAUTOHIDEBAREX.toLong()), bar).toLong() != 0L
    }

    private fun hover(on: Boolean) {
        if (maxHover.value != on) edt { maxHover.value = on }
    }

    private fun edt(block: () -> Unit) = SwingUtilities.invokeLater(block)
}

/**
 * Windows' "Animation effects" setting into [Motion.reduced], on the EDT: read when each process starts (the tray and
 * its overlays, the installer) and on the main window's WM_SETTINGCHANGE.
 */
fun readMotion() {
    if (!System.getProperty("os.name").startsWith("Windows")) return
    runCatching {
        val on = IntByReference()
        if (Win.user.SystemParametersInfoW(SPI_GETCLIENTAREAANIMATION, 0, on, 0))
            SwingUtilities.invokeLater { Motion.reduced.value = on.value == 0 }
    }
}
