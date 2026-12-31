package com.aston4215.clark.control

import android.accessibilityservice.AccessibilityService
import android.accessibilityservice.AccessibilityServiceInfo
import android.accessibilityservice.GestureDescription
import android.accessibilityservice.GestureDescription.StrokeDescription
import android.accessibilityservice.TouchInteractionController
import android.app.KeyguardManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Path
import android.graphics.Rect
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import android.view.Display
import android.view.MotionEvent
import android.view.View
import android.view.ViewConfiguration
import android.view.WindowManager
import android.view.accessibility.AccessibilityEvent
import android.view.accessibility.AccessibilityManager
import android.view.accessibility.AccessibilityNodeInfo
import android.view.accessibility.AccessibilityNodeInfo.AccessibilityAction
import android.view.accessibility.AccessibilityWindowInfo
import com.aston4215.clark.Act
import com.aston4215.clark.BinaryFrame
import com.aston4215.clark.CONTROL_SILENT_SECONDS
import com.aston4215.clark.ControlEnd
import com.aston4215.clark.ControlEnded
import com.aston4215.clark.ControlReady
import com.aston4215.clark.ControlStart
import com.aston4215.clark.DeviceMessage
import com.aston4215.clark.Form
import com.aston4215.clark.LinkMessage
import com.aston4215.clark.Look
import com.aston4215.clark.Looked
import com.aston4215.clark.Observation
import com.aston4215.clark.Observe
import com.aston4215.clark.link.onMain
import com.aston4215.clark.state.foregroundReport
import com.aston4215.clark.state.lastInput
import com.aston4215.clark.voice.TalkNow
import com.aston4215.clark.voice.Talking
import java.io.ByteArrayOutputStream
import java.util.concurrent.CompletableFuture
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.CountDownLatch
import java.util.concurrent.ExecutionException
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.launch

/** A drag, and the swipe a scroll falls back to, takes this long. */
const val SWIPE_MS = 300L
/**
 * AccessibilityService.ACCESSIBILITY_TAKE_SCREENSHOT_REQUEST_INTERVAL_TIMES_MS (@hide, SDK 37): the system's interval
 * between screenshots, copied; a refusal for it waits this long and asks again.
 */
const val SCREENSHOT_INTERVAL_MS = 333L
/** The touch lock is in force within this, or the hold goes without it. */
private const val LOCK_WAIT_MS = 1000L
private const val LOCK_POLL_MS = 20L
private const val JPEG_QUALITY = 90
private const val TAG = "clark.control"
private const val SYSTEM_UI = "com.android.systemui"

private val SCROLLS =
    mapOf(
        "up" to android.R.id.accessibilityActionScrollUp,
        "down" to android.R.id.accessibilityActionScrollDown,
        "left" to android.R.id.accessibilityActionScrollLeft,
        "right" to android.R.id.accessibilityActionScrollRight,
    )

/**
 * Phone Use's executor: the owner turns it on in Accessibility settings. `current` is the bound service, null while it
 * is off. It only executes: the session (`Control`) runs on its own thread and calls in.
 */
class ControlService : AccessibilityService(), Phone, Screen, LockScreen {
    @Volatile private var handles: List<AccessibilityNodeInfo> = emptyList() // by node index, of the last read

    override fun onServiceConnected() {
        current = this
        // The system keeps a crashed service's flags and gives them to the next process: a lock no session holds goes
        // first.
        if (!Form.WATCH)
            runCatching { serviceInfo = serviceInfo.apply { flags = touchLocked(flags, false) } }
                .onFailure { Log.w(TAG, "a left touch lock was not taken away: ${it::class.simpleName}") }
        if (!Form.WATCH)
            runCatching { show("ear") { earView(this) { if (system.owner()) lastInput.input() } } }
                .onFailure { Log.w(TAG, "the owner's touches are not heard: ${it::class.simpleName}") }
        talkWatch =
            CoroutineScope(Dispatchers.Main).launch {
                launch { TalkNow.level.collect { pill?.level(it) } }
                TalkNow.outsideCall().collect(::drawPill)
            }
    }

    // The talking pill (board A-3B): an overlay of this service while the phone talks with Clark, unless a call shows
    // it.
    private var talkWatch: Job? = null
    private var pill: TalkPill? = null // main thread only

    private fun drawPill(talk: Talking?) {
        if (Form.WATCH || talk == null) { // the watch's talk has its own screen, which this would cover
            pill?.stop()
            pill = null
            return show("pill", null)
        }
        val shown =
            pill
                ?: TalkPill(this, TalkNow::toggleMute) { TalkNow.end() }
                    .also { made ->
                        pill = made
                        show("pill") { made.view to made.params }
                    }
        shown.draw(talk)
    }

    override fun onUnbind(intent: Intent?): Boolean {
        gone()
        return super.onUnbind(intent)
    }

    override fun onDestroy() {
        gone()
        super.onDestroy()
    }

    // The system's answers (gesture done, screenshot taken) still awaited; an unbound service gives none.
    @Volatile private var unbound = false
    private val pending: MutableSet<CompletableFuture<*>> = ConcurrentHashMap.newKeySet()

    private fun gone() {
        current = null
        talkWatch?.cancel()
        talkWatch = null
        pill?.stop()
        pill = null
        unbound = true
        pending.forEach { it.cancel(false) }
        // Belt and braces: the system takes a gone service's overlays and receivers away itself; each removal is tried
        // on its own, so one failing leaves none of the others up.
        runCatching { onScreenOff(null) }
        runCatching { onSystemUse(null) }
        views.keys.toList().forEach { runCatching { show(it, null) } }
    }

    /**
     * `future`'s value once the system answers. Ends with CancellationException when the service is unbound, and with
     * InterruptedException when the session ends (it interrupts its worker).
     */
    private fun <T> answer(future: CompletableFuture<T>): T {
        pending += future
        try {
            if (unbound) future.cancel(false)
            return future.get()
        } catch (e: ExecutionException) {
            throw e.cause ?: e
        } finally {
            pending -= future
        }
    }

    override fun onAccessibilityEvent(event: AccessibilityEvent?) {
        ControlService.settle.event() // any change of the screen, Clark's own actions included
        if (event?.eventType == AccessibilityEvent.TYPE_WINDOW_CONTENT_CHANGED) return // frequent: settle only
        when (event?.eventType) {
            // Only under the touch lock, or a screen reader: without touch exploration the system sends none, and
            // `earView` hears the owner. Clark's own gestures raise these too: only the owner's count as input.
            AccessibilityEvent.TYPE_TOUCH_INTERACTION_START -> if (system.owner()) lastInput.input()
            AccessibilityEvent.TYPE_WINDOW_STATE_CHANGED ->
                event.packageName?.toString()?.takeIf { it != SYSTEM_UI && it != packageName }?.let(foregroundReport)
        }
        if (system.watching) system.seen(shown()) // a window change (control_service.xml's event types)
    }

    override fun onInterrupt() {}

    /** The active app's window, the system's windows (dialogs, bars) and the keyboard; never a PIP or an overlay. */
    private fun readable(w: AccessibilityWindowInfo) =
        !w.isInPictureInPictureMode &&
            when (w.type) {
                AccessibilityWindowInfo.TYPE_APPLICATION -> w.isActive || w.isFocused
                AccessibilityWindowInfo.TYPE_INPUT_METHOD,
                AccessibilityWindowInfo.TYPE_SYSTEM -> true
                else -> false
            }

    private fun activeRoot(): AccessibilityNodeInfo? = windows.firstOrNull { it.isActive }?.root

    @Suppress("DEPRECATION") // isChecked: getChecked is API 36, minSdk is 34
    private fun raw(n: AccessibilityNodeInfo): Raw {
        val ids = n.actionList.map { it.id }.toSet()
        val editable = n.isEditable
        val ops = buildList {
            if (AccessibilityNodeInfo.ACTION_CLICK in ids) {
                add("click")
                if (n.isCheckable) add("toggle")
            }
            if (AccessibilityNodeInfo.ACTION_LONG_CLICK in ids) add("right_click")
            if (AccessibilityNodeInfo.ACTION_SET_TEXT in ids) add("set_text")
            if (
                AccessibilityNodeInfo.ACTION_SCROLL_FORWARD in ids ||
                    AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD in ids ||
                    SCROLLS.values.any { it in ids }
            )
                add("scroll")
            if (AccessibilityNodeInfo.ACTION_EXPAND in ids || AccessibilityNodeInfo.ACTION_COLLAPSE in ids)
                add("expand")
            if (AccessibilityNodeInfo.ACTION_SELECT in ids) add("select")
        }
        val states =
            listOfNotNull(
                "disabled".takeIf { !n.isEnabled },
                "checked".takeIf { n.isCheckable && n.isChecked },
                "selected".takeIf { n.isSelected },
                "expanded".takeIf { AccessibilityNodeInfo.ACTION_COLLAPSE in ids },
                "focused".takeIf { n.isFocused },
                "offscreen".takeIf { !n.isVisibleToUser },
            )
        val name = (n.contentDescription ?: if (editable) n.hintText else n.text)?.toString() ?: ""
        val value = if (editable) (if (n.isShowingHintText) "" else n.text?.toString() ?: "") else null
        val children = (0 until n.childCount).mapNotNull { n.getChild(it) }.map(::raw)
        return Raw(
            role(n.className?.toString(), editable),
            name,
            value,
            n.isPassword,
            states,
            Rect().also(n::getBoundsInScreen).sides(),
            n.viewIdResourceName,
            ops,
            children,
            n,
        )
    }

    private fun Rect.sides() = listOf(left, top, right, bottom)

    override fun read(): Observation {
        val all = windows
        val app = all.firstOrNull { it.isActive }?.root?.packageName?.toString() ?: ""
        val roots = all.filter(::readable).mapNotNull { it.root }.map(::raw)
        val (nodes, live) = toNodes(roots)
        handles = live.map { it as AccessibilityNodeInfo }
        val (width, height) = size()
        return Observation(app, host(roots, app), nodes, false, width, height, 0)
    }

    override fun app() = activeRoot()?.packageName?.toString() ?: ""

    override fun address(): String? {
        val root = activeRoot() ?: return null
        val app = root.packageName?.toString() ?: return null
        return if (app in URL_BARS) host(listOf(raw(root)), app) else null
    }

    override fun inApp(i: Int) = handles.getOrNull(i)?.packageName?.toString()?.let { it == app() } == true

    override fun own(i: Int?, points: List<Pair<Int, Int>>): Boolean {
        val shown = windows.filter {
            it.type != AccessibilityWindowInfo.TYPE_ACCESSIBILITY_OVERLAY
        } // front to back; the border and the hold are no app
        return app() == packageName ||
            i?.let(handles::getOrNull)?.packageName?.toString() == packageName ||
            points.any { (x, y) ->
                shown
                    .firstOrNull { w -> Rect().also(w::getBoundsInScreen).contains(x, y) }
                    ?.root
                    ?.packageName
                    ?.toString() == packageName
            }
    }

    override fun node(i: Int, op: String, text: String?): Boolean = system.own { nodeAction(i, op, text) }

    private fun nodeAction(i: Int, op: String, text: String?): Boolean {
        val n = handles.getOrNull(i) ?: return false
        val has = { id: Int -> n.actionList.any { it.id == id } }
        return when (op) {
            "click" -> n.performAction(AccessibilityNodeInfo.ACTION_CLICK)
            "long_click" -> n.performAction(AccessibilityNodeInfo.ACTION_LONG_CLICK)
            "focus" -> n.performAction(AccessibilityNodeInfo.ACTION_FOCUS)
            "select" -> n.performAction(AccessibilityNodeInfo.ACTION_SELECT)
            "expand" ->
                n.performAction(
                    if (has(AccessibilityNodeInfo.ACTION_COLLAPSE)) AccessibilityNodeInfo.ACTION_COLLAPSE
                    else AccessibilityNodeInfo.ACTION_EXPAND
                )
            "set_text" -> setText(n, text ?: "")
            else -> {
                val dir = op.removePrefix("scroll_")
                val directional = SCROLLS[dir] ?: return false
                when {
                    has(directional) -> n.performAction(directional)
                    dir == "down" || dir == "right" -> n.performAction(AccessibilityNodeInfo.ACTION_SCROLL_FORWARD)
                    else -> n.performAction(AccessibilityNodeInfo.ACTION_SCROLL_BACKWARD)
                }
            }
        }
    }

    private fun setText(n: AccessibilityNodeInfo, text: String) =
        n.performAction(
            AccessibilityNodeInfo.ACTION_SET_TEXT,
            Bundle().apply { putCharSequence(AccessibilityNodeInfo.ACTION_ARGUMENT_SET_TEXT_CHARSEQUENCE, text) },
        )

    @Volatile private var gesture: CompletableFuture<Boolean>? = null // the last one dispatched

    /**
     * Stops the gesture still running. The platform has no call for it: a gesture that continues a stroke it never got
     * makes it cancel what is pending and send ACTION_CANCEL, and is itself refused (AOSP MotionEventInjector).
     */
    private fun stopGesture() {
        gesture = null // its cancel is Clark's own, not the owner's touch (`cut`)
        val stroke = StrokeDescription(line(0, 0), 0, 1, true).continueStroke(line(0, 0), 0, 1, false)
        dispatchGesture(GestureDescription.Builder().addStroke(stroke).build(), null, null)
    }

    /** Dispatches the strokes and waits for the system to finish or cancel them. */
    private fun gesture(vararg strokes: StrokeDescription): Boolean {
        val builder = GestureDescription.Builder()
        strokes.forEach { builder.addStroke(it) }
        val done = CompletableFuture<Boolean>()
        val callback =
            object : GestureResultCallback() {
                override fun onCompleted(gestureDescription: GestureDescription?) {
                    done.complete(true)
                }

                override fun onCancelled(gestureDescription: GestureDescription?) {
                    // Before the answer, so that nothing follows it. Not for one an ended session left running: the
                    // next
                    // session's own first gesture cancels that.
                    if (gesture === done) system.cut()
                    done.complete(false)
                }
            }
        if (Thread.currentThread().isInterrupted) throw InterruptedException() // the session ended: no gesture
        gesture = done
        delegated = false
        return system.own { // its hold flips and window changes are Clark's
            passing(this, ::stopGesture) { // the input hold lets it through
                if (!dispatchGesture(builder.build(), callback, null)) false
                else
                    answer(done) &&
                        (!touchLocked || delegated) // the callback comes on the main thread; sessions never run there
            }
        }
    }

    private fun line(x: Int, y: Int, x2: Int = x, y2: Int = y) =
        Path().apply {
            moveTo(x.toFloat(), y.toFloat())
            lineTo(x2.toFloat(), y2.toFloat())
        }

    override fun tap(x: Int, y: Int, times: Int): Boolean {
        val tap = ViewConfiguration.getTapTimeout().toLong() // the platform's documented tap (dispatchGesture's doc)
        return gesture(*Array(times) { StrokeDescription(line(x, y), it * 2 * tap, tap) })
    }

    // a duration over GestureDescription.getMaxGestureDuration() makes StrokeDescription throw: the batch stops failed
    override fun longPress(x: Int, y: Int, ms: Int) = gesture(StrokeDescription(line(x, y), 0, ms.toLong()))

    override fun openLink(url: String) = system.own {
        startActivity(Intent(Intent.ACTION_VIEW, android.net.Uri.parse(url)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
        true
    }

    override fun swipe(x: Int, y: Int, x2: Int, y2: Int) = gesture(StrokeDescription(line(x, y, x2, y2), 0, SWIPE_MS))

    override fun global(name: String): Boolean {
        val (action, opens) =
            when (name) {
                "back" -> GLOBAL_ACTION_BACK to "home" // from an app's first screen
                "home" -> GLOBAL_ACTION_HOME to "home"
                "recents" -> GLOBAL_ACTION_RECENTS to "home" // the home app's recents screen
                "notifications" -> GLOBAL_ACTION_NOTIFICATIONS to "shade"
                else -> return false
            }
        return system.own(setOf(opens), homeKey = name == "home") { performGlobalAction(action) }
    }

    override fun enter() = system.own {
        findFocus(AccessibilityNodeInfo.FOCUS_INPUT)?.performAction(AccessibilityAction.ACTION_IME_ENTER.id) == true
    }

    override fun input(text: String, replace: Boolean, app: String?, part: String?): Boolean = system.own {
        typeIn(text, replace, app, part)
    }

    private fun typeIn(text: String, replace: Boolean, app: String?, part: String?): Boolean {
        val f = findFocus(AccessibilityNodeInfo.FOCUS_INPUT) ?: return false
        if (!f.isEditable || (app != null && f.packageName?.toString() != app)) return false
        // the node the text goes to, not a read of an earlier moment: a password only into a password field
        if (part != null && f.isPassword != (part == "password")) throw FieldRefused(part)
        // A password field's text reads masked: typing into one replaces it.
        val current = if (f.isShowingHintText || f.isPassword) "" else f.text?.toString() ?: ""
        val (s, e) = f.textSelectionStart to f.textSelectionEnd
        val new =
            when {
                replace -> text
                s in 0..current.length && e in s..current.length ->
                    current.substring(0, s) + text + current.substring(e)
                else -> current + text
            }
        return setText(f, new)
    }

    override fun openApp(name: String): Boolean {
        val pm = packageManager
        val launcher = Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER)
        val pkg =
            pm.getLaunchIntentForPackage(name)?.let { name }
                ?: pm.queryIntentActivities(launcher, PackageManager.ResolveInfoFlags.of(0))
                    .firstOrNull { it.loadLabel(pm).toString().equals(name, ignoreCase = true) }
                    ?.activityInfo
                    ?.packageName
                ?: return false
        refuseOwn(pkg, packageName, Form.WATCH)
        val intent = pm.getLaunchIntentForPackage(pkg) ?: return false
        return system.own(if (pkg in homes) setOf("home") else emptySet()) {
            startActivity(intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
            true
        }
    }

    override fun sleep(ms: Long) = Thread.sleep(ms)

    /**
     * The active window alone (`takeScreenshotOfWindow`, API 34 = minSdk) when it fills the screen and no keyboard is
     * up: the border and the other overlays are left out. Otherwise the whole screen, border included, so that its
     * pixels stay screen pixels for click_at and drag, and the keyboard or a smaller window is in it.
     */
    override fun screenshot(): Shot? {
        val all = windows
        val app =
            all.firstOrNull { it.isActive }
                ?.takeIf { w ->
                    Rect().also(w::getBoundsInScreen) == bounds() &&
                        all.none { it.type == AccessibilityWindowInfo.TYPE_INPUT_METHOD }
                }
        while (true) {
            val result = CompletableFuture<Any>() // ScreenshotResult, or the error code
            val callback =
                object : TakeScreenshotCallback {
                    override fun onSuccess(screenshot: ScreenshotResult) {
                        result.complete(screenshot)
                    }

                    override fun onFailure(errorCode: Int) {
                        result.complete(errorCode)
                    }
                }
            if (app != null) takeScreenshotOfWindow(app.id, { it.run() }, callback)
            else takeScreenshot(Display.DEFAULT_DISPLAY, { it.run() }, callback)
            when (val r = answer(result)) {
                is ScreenshotResult -> return jpeg(r)
                // interruptible: the session's end stops the retry
                ERROR_TAKE_SCREENSHOT_INTERVAL_TIME_SHORT -> Thread.sleep(SCREENSHOT_INTERVAL_MS)
                else -> {
                    Log.w(TAG, "no screenshot: error $r")
                    return null
                } // a secure window, for one
            }
        }
    }

    private fun jpeg(r: ScreenshotResult): Shot? =
        r.hardwareBuffer.use { buffer ->
            val hardware = Bitmap.wrapHardwareBuffer(buffer, r.colorSpace) ?: return null
            val full = hardware.copy(Bitmap.Config.ARGB_8888, false)
            hardware.recycle()
            val scale = minOf(1.0, SCREENSHOT_EDGE.toDouble() / maxOf(full.width, full.height))
            val bitmap =
                if (scale == 1.0) full
                else
                    Bitmap.createScaledBitmap(
                            full,
                            Math.round(full.width * scale).toInt(),
                            Math.round(full.height * scale).toInt(),
                            true,
                        )
                        .also { full.recycle() }
            val out = ByteArrayOutputStream()
            bitmap.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
            bitmap.recycle()
            Shot(out.toByteArray(), scale)
        }

    // Screen (Hold.kt): the session's overlays, the side key's screen-off and the PIP window.

    private val views = mutableMapOf<String, View>() // the overlays shown, by name; main thread only
    private var screenOff: BroadcastReceiver? = null // main thread only
    private var homeKey: BroadcastReceiver? = null // the watch's; main thread only
    private val system = SystemUse(SystemClock::uptimeMillis, ::recheck, touchTakes = Form.WATCH)
    // The home apps' packages while system use is watched. Settings' FallbackHome (priority -1000, shown only while
    // the phone boots) is left out: the Settings app is no home screen.
    @Volatile private var homes = emptySet<String>()
    private var homeless = false // logged once: no home app found

    /** Shows overlay `name` as `make` makes it, replacing one shown, or takes it away when `make` is null. */
    private fun show(name: String, make: (() -> Pair<View, WindowManager.LayoutParams>)?): Unit = onMain {
        val wm = getSystemService(WindowManager::class.java)
        views.remove(name)?.let(wm::removeViewImmediate)
        make?.invoke()?.let { made ->
            wm.addView(made.first, made.second)
            views[name] = made.first
        }
    }

    override val isWatch
        get() = Form.WATCH

    // Posted: it is asked for under Control's lock, which the main thread may be waiting for.
    override fun letGo() {
        Handler(Looper.getMainLooper()).post { runCatching { show("hold", null) } }
    }

    private fun lit() = getSystemService(PowerManager::class.java).isInteractive

    /** A watch always gets its notice: it hears no touch, and a dark one on the wrist is no idle one. */
    override fun inUse(clarksUnlock: Boolean) =
        Form.WATCH || inUse(lit(), locked(), clarksUnlock, lastInput.lastMs, System.currentTimeMillis())

    override fun notice(shown: Boolean, purpose: String?, onStop: (() -> Unit)?) {
        // A dark watch is lit for it. One that stays dark is not taken (`border`).
        if (Form.WATCH && shown && !lit()) {
            system.lighting()
            runCatching(::wake).onFailure { Log.w(TAG, "the watch was not lit: ${it::class.simpleName}") }
        }
        show(
            "notice",
            if (!shown) null
            else ({ if (Form.WATCH) watchNoticeView(this, purpose, onStop ?: {}) else noticeView(this, purpose) }),
        )
    }

    override fun hold(shown: Boolean): Boolean {
        if (Form.WATCH) return false.also { show("hold", if (shown) ({ holdView(this, system) }) else null) }
        if (!shown) {
            try {
                lockTouch(false)
            } finally {
                show("hold", null)
            } // each on its own: neither may keep the owner out
            return false
        }
        show("hold") { holdView(this, system) }
        if (!lockTouch(true)) return false
        // The lock does the hold's work; the overlay only keeps the screen on, and Clark's gestures need not wait for
        // it.
        touchable(false)
        touchLocked = true
        return true
    }

    @Volatile private var touchLocked = false // the touch lock is in force
    @Volatile private var delegated = false // the system took the last injected gesture through the lock

    private val swallow =
        object : TouchInteractionController.Callback {
            // The owner's touch goes nowhere: nothing asks the system to explore, drag or pass it. Clark's own gesture,
            // which
            // comes from no input device, is passed on as it is.
            override fun onMotionEvent(event: MotionEvent) {
                if (event.actionMasked == MotionEvent.ACTION_DOWN && injected(event.deviceId))
                    getTouchInteractionController(Display.DEFAULT_DISPLAY).requestDelegating()
            }

            override fun onStateChanged(state: Int) {
                if (state == TouchInteractionController.STATE_DELEGATING) delegated = true
            }
        }

    /**
     * The touch lock: while touch exploration is on and this service says it detects the gestures itself, the system
     * hands it every real touch before any window or system gesture (back, home, recents, the shade) gets it. Returns
     * whether it is in force. A service that crashed takes it away as it connects again. The callback is there before
     * the flag and goes after it: without it the system would explore by touch, as for a screen reader.
     */
    private fun lockTouch(on: Boolean): Boolean {
        touchLocked = false
        onMain {
            val touches = getTouchInteractionController(Display.DEFAULT_DISPLAY)
            if (on) touches.registerCallback(null, swallow)
            serviceInfo = serviceInfo.apply { flags = touchLocked(flags, on) }
            if (!on) touches.unregisterCallback(swallow)
        }
        if (!on) return false
        val manager = getSystemService(AccessibilityManager::class.java)
        val until = SystemClock.uptimeMillis() + LOCK_WAIT_MS
        while (!manager.isTouchExplorationEnabled) { // the system turns it on a moment later
            if (SystemClock.uptimeMillis() > until) {
                Log.w(TAG, "the touch lock did not come on: the hold's overlay alone keeps the touches")
                lockTouch(false)
                return false
            }
            Thread.sleep(LOCK_POLL_MS)
        }
        return true
    }

    override fun border(shown: Boolean) {
        check(!shown || !Form.WATCH || lit()) { "nobody sees a border on a dark watch" }
        show("border", if (shown) ({ borderView(this) }) else null)
    }

    override fun touchable(on: Boolean) {
        if (touchLocked) return
        val changed = onMain {
            val view = views["hold"] ?: return@onMain false
            val params = view.layoutParams as WindowManager.LayoutParams
            params.flags = touchable(params.flags, on) // FLAG_KEEP_SCREEN_ON stays
            system.flipped() // a touch it cancels is Clark's
            getSystemService(WindowManager::class.java).updateViewLayout(view, params)
            true
        }
        // The relayout runs at the view's next traversal, which holds the main thread's later tasks back: once this
        // empty one has run, the window manager has the new flags.
        if (changed) onMain { system.flipped(through = !on) } // a touch down before now met the old flags
    }

    override fun onScreenOff(run: (() -> Unit)?) = onMain {
        screenOff?.let(::unregisterReceiver)
        screenOff = run?.let {
            object : BroadcastReceiver() {
                    override fun onReceive(context: Context, intent: Intent) {
                        if (!Form.WATCH)
                            lastInput.input() // the side key: the owner is there, also for a next session (`inUse`)
                        it()
                    }
                }
                .also { r -> registerReceiver(r, IntentFilter(Intent.ACTION_SCREEN_OFF), RECEIVER_NOT_EXPORTED) }
        }
    }

    override fun onSystemUse(run: (() -> Unit)?) = onMain {
        homes =
            if (run == null) emptySet()
            else
                packageManager
                    .queryIntentActivities(
                        Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_HOME),
                        PackageManager.ResolveInfoFlags.of(0),
                    )
                    .filter { it.priority >= 0 }
                    .map { it.activityInfo.packageName }
                    .toSet()
        if (run != null && homes.isEmpty() && !homeless) {
            homeless = true
            Log.w(TAG, "no home app found: the owner's home and recents are seen only as touches the system took")
        }
        system.watch(run, if (run != null) shown() else emptySet())
        homeKey?.let(::unregisterReceiver)
        homeKey =
            if (run == null || !Form.WATCH) null
            else
                object : BroadcastReceiver() {
                        override fun onReceive(context: Context, intent: Intent) {
                            if (intent.getStringExtra("reason") == "homekey")
                                system.home() // PhoneWindowManager.startDockOrHome
                        }
                    }
                    .also { r ->
                        // Apps may no longer send it (API 31), only the system, whose word a receiver not exported
                        // still gets.
                        @Suppress("DEPRECATION")
                        registerReceiver(r, IntentFilter(Intent.ACTION_CLOSE_SYSTEM_DIALOGS), RECEIVER_NOT_EXPORTED)
                    }
    }

    /** After a settle: what Clark's action did not expect and is still shown is the owner's. */
    private fun recheck(ms: Long) {
        Handler(Looper.getMainLooper()).postDelayed({ if (system.watching) system.seen(shown()) }, ms)
    }

    /**
     * What the system shows that the owner may have opened (SystemUse): "home" when the active window is the home app's
     * (on Samsung and Pixel its recents screen too), "shade" for a System UI system window over at least half the
     * screen (the notification shade or quick settings; the status bar and the navigation handle are thin). No window
     * title: it is in the phone's language. "lock" on a watch: it locks with its screen lit, and an app may not ask to
     * be told.
     */
    private fun shown(): Set<String> {
        val all = windows
        val active = all.firstOrNull { it.isActive }?.takeIf { it.type == AccessibilityWindowInfo.TYPE_APPLICATION }
        val app = active?.root?.packageName?.toString()
        val height = size().second
        return setOfNotNull(
            "home".takeIf { app in homes },
            "lock".takeIf { Form.WATCH && locked() },
            "shade"
                .takeIf {
                    all.any { w ->
                        w.type == AccessibilityWindowInfo.TYPE_SYSTEM &&
                            Rect().also(w::getBoundsInScreen).height() * 2 >= height &&
                            w.root?.packageName?.toString() == SYSTEM_UI
                    }
                },
        )
    }

    override fun wake() =
        startActivity(
            Intent(this, WakeActivity::class.java)
                .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK or Intent.FLAG_ACTIVITY_NO_ANIMATION)
        )

    private fun pipWindow() = windows.firstOrNull { it.isInPictureInPictureMode }

    override fun pip() = pipWindow()?.let { w -> Rect().also(w::getBoundsInScreen).sides() }

    override fun closePip() = pipWindow()?.root?.performAction(AccessibilityNodeInfo.ACTION_DISMISS) == true

    private fun bounds() = getSystemService(WindowManager::class.java).maximumWindowMetrics.bounds

    override fun size() = bounds().let { it.width() to it.height() }

    // LockScreen (Unlock.kt): read and touched only by the unlock, never sent anywhere.

    override fun locked() = getSystemService(KeyguardManager::class.java).isKeyguardLocked

    override fun dismiss() =
        startActivity(
            Intent(this, UnlockActivity::class.java)
                .addFlags(
                    Intent.FLAG_ACTIVITY_NEW_TASK or
                        Intent.FLAG_ACTIVITY_NO_ANIMATION or
                        Intent.FLAG_ACTIVITY_EXCLUDE_FROM_RECENTS
                )
        )

    override fun close() = UnlockActivity.close()

    /** The keyguard's windows only (System UI): a keypad another app draws is never entered into. */
    override fun bouncer() =
        windows.mapNotNull { it.root }.filter { it.packageName?.toString() == SYSTEM_UI }.map(::raw)

    override fun press(handle: Any?) =
        (handle as? AccessibilityNodeInfo)?.performAction(AccessibilityNodeInfo.ACTION_CLICK) == true

    override fun draw(points: List<Pair<Int, Int>>, ms: Long): Boolean {
        val path = Path()
        points.forEachIndexed { i, (x, y) ->
            if (i == 0) path.moveTo(x.toFloat(), y.toFloat()) else path.lineTo(x.toFloat(), y.toFloat())
        }
        return gesture(StrokeDescription(path, 0, ms))
    }

    override fun relock() = performGlobalAction(GLOBAL_ACTION_LOCK_SCREEN)

    companion object {
        /** Fed by every content or window change; the session's `runBatch` waits on it after each action. */
        val settle = Settle()

        @Volatile
        var current: ControlService? = null
            private set

        /** What opens now may be Clark's doing, not the owner's (`SystemUse.opens`). */
        fun opens() = current?.system?.opens() == true

        /** An action of Clark's runs or has just ended (`SystemUse.owner`). */
        fun acts() = current?.system?.owner() == false

        /** Whether the owner turned the service on (the `control` state; the settings buttons). */
        fun enabled(context: Context): Boolean =
            context
                .getSystemService(AccessibilityManager::class.java)
                .getEnabledAccessibilityServiceList(AccessibilityServiceInfo.FEEDBACK_ALL_MASK)
                .any {
                    it.resolveInfo.serviceInfo.packageName == context.packageName &&
                        it.resolveInfo.serviceInfo.name == ControlService::class.java.name
                }
    }
}

private class Ended : RuntimeException("the session is ending")

/**
 * One control session at a time, as control.py `serve_control` on Windows: `ControlReady` (`control_off` without the
 * service, `locked` while the phone is locked), then `Observe` and `Act` until the controller ends it, the emergency
 * stop (`ControlEnd` stopped), a take-back, or the link dropping. Screenshots go as kind-3 frames after the message
 * that asked for one. `handle`, `linkLost` and `takeBack` may come from any thread; each session runs on its own.
 *
 * `watch`, `take` and `release` are `Takeover`'s (Hold.kt: screen-off watch; notice, PIP, input hold, border): `watch`
 * runs first (before an unlock, D-CP), `take` before ControlReady ok, `release` at every end after it; the side key's
 * screen-off and the owner's system use call `takeBack`.
 *
 * `barred` (`Form.barred`): why Clark may not use the device now, null when it may; `running`: it holds it. Asked at
 * the start, after the notice, and before each step: a session is refused with it, or taken back when it runs. `letGo`:
 * `Takeover.letGo`.
 */
class Control(
    private val send: (DeviceMessage) -> Boolean, // false while disconnected
    private val frame: (ByteArray) -> Boolean,
    private val phone: () -> Phone?,
    private val locked: () -> Boolean,
    private val log: (String) -> Unit = {},
    private val watch: () -> Unit = {}, // Takeover.watch: the side key's screen-off is a take-back from here
    private val take: (notice: Boolean, purpose: String?) -> Unit = { _, _ -> },
    private val release: (taken: Boolean) -> Unit = {},
    private val unlock: () -> String = { "locked" }, // Unlock.unlock: entered, already, locked or unlock_paused
    private val entered: () -> Boolean = { false }, // Unlock.entered: the last unlock touched the keyguard
    private val relock: () -> Unit = {},
    private val settle: Settle = Settle.NONE,
    private val barred: (running: Boolean) -> String? = { null },
    private val letGo: () -> Unit = {},
    private val silentMs: Long = CONTROL_SILENT_SECONDS * 1000L,
) {
    private var session: Session? = null

    /** Clark holds the phone: whatever is pressed on it now is Clark's own doing (the owner's touch is a take-back). */
    @Synchronized fun active() = session?.let { it.holding && !it.ended() } == true

    @Synchronized
    fun handle(message: LinkMessage) {
        val open = session?.takeIf { !it.ended() }
        if (message is Look) return look(message, busy = open != null)
        if (open != null) return open.put(message)
        if (message !is ControlStart) return // a late message of a session already over
        // Every earlier worker still alive, the chain carried forward: a session ended while it waited does not let
        // the next one past a session still releasing. Never two holds at once.
        val before = session?.let { (it.before + listOfNotNull(it.worker)).filter(Thread::isAlive) } ?: emptyList()
        session =
            Session(message.session, message.unlock, message.purpose, before).also { s ->
                s.worker =
                    thread(name = "clark-control") {
                        try {
                            before.forEach(Thread::join)
                        } catch (
                            e: InterruptedException) { // this session ended while it waited: `run` only reports that
                        }
                        s.run()
                    }
            }
    }

    /**
     * `device_look`: one read of the screen outside any session (no take, border, hold, PIP or input), on its own
     * thread. A locked phone is read like any screen (the keyguard's tree; no unlock). A look during a session is
     * `busy`; without the service it is `control_off`. The emergency stop is answered by device-link.
     */
    private fun look(m: Look, busy: Boolean) {
        fun empty(outcome: String, note: String? = null) =
            Looked("", null, emptyList(), false, 0, 0, m.seq, outcome, note)
        fun name(e: Throwable) = e::class.simpleName ?: e.javaClass.name // an anonymous class has no simple name
        if (busy) {
            send(empty("busy"))
            return
        }
        thread(name = "clark-look") {
            // Exactly one Looked on every path, an Error (an OOM encoding the screenshot) included: the controller
            // waits for it with no bound.
            var shot: Shot? = null
            val answer =
                try {
                    val p = phone()
                    if (p == null) {
                        empty("control_off")
                    } else if (barred(false) == "not_worn") {
                        empty("control_off", "The watch is not on the owner's wrist.")
                    } else {
                        shot = if (m.screenshot) p.screenshot() else null
                        val seen = p.read()
                        Looked(seen.app, seen.host, seen.nodes, shot != null, seen.width, seen.height, m.seq, "ok")
                    }
                } catch (e: Throwable) {
                    shot = null
                    log("control: a look failed: ${name(e)}") // never the message: it may quote screen text
                    empty("failed", "The screen could not be read (${name(e)}).")
                }
            send(answer)
            try {
                shot?.let { frame(BinaryFrame.pack(BinaryFrame.SCREEN, m.seq.toLong(), it.jpeg)) }
            } catch (e: Throwable) {
                log("control: a look's frame was not sent: ${name(e)}")
            }
        }
    }

    /** The link dropped: the session ends at once, nothing more is sent. */
    @Synchronized fun linkLost() = session?.end(null)

    /** The owner took the phone back (the side key, or system navigation or the status bar: SystemUse). */
    @Synchronized fun takeBack() = back(refuse = false)

    /**
     * The device is needed, or gone, without the owner's touch (a ring, an alarm, a watch off the wrist). A session
     * that runs is taken back; one not begun yet is refused, or the owner's hold would follow a call.
     */
    @Synchronized fun makeWay() = back(refuse = true)

    private fun back(refuse: Boolean) {
        val s = session?.takeIf { !it.ended() } ?: return
        s.refused = refuse && !s.holding
        letGo()
        s.end("taken_back")
    }

    private inner class Session(val id: String, val unlocks: Boolean, val purpose: String?, val before: List<Thread>) {
        val queue = LinkedBlockingQueue<Any>()
        val ending = CountDownLatch(1)
        @Volatile var reason: String? = null // the ControlEnded reason; null: the controller ended or left
        @Volatile var refused = false // ended by `makeWay` before that
        var worker: Thread? = null
        @Volatile var holding = false // from ControlReady ok; before it (the notice) the owner still acts

        fun put(m: LinkMessage) {
            if (m !is ControlEnd) return queue.put(m)
            if (m.session == id) end(if (m.reason == "stopped") "stopped" else null) // another session's end: late
        }

        /**
         * Under Control's lock. The worker is interrupted: a wait on the system (a gesture, a screenshot, its interval
         * retry) or on the next message ends at once.
         */
        fun end(why: String?) {
            if (ending.count == 0L) return
            reason = why
            ending.countDown()
            queue.put(END)
            worker?.interrupt()
        }

        /** Over before the releases, under Control's lock: no `end` can interrupt them. */
        private fun over() = synchronized(this@Control) { ending.countDown() }

        fun ended() = ending.count == 0L

        private fun out(m: DeviceMessage) {
            if (ended()) throw Ended()
            if (!send(m)) {
                end(null)
                throw Ended()
            }
        }

        /** A session that never starts: over before its answer goes, so the next ControlStart opens a new one. */
        private fun refuse(outcome: String) {
            over()
            send(ControlReady(id, outcome))
        }

        private fun giveBack(): Nothing {
            takeBack()
            throw Ended()
        }

        fun run() {
            try {
                if (ended()) return // ended while the previous session released
                val p = phone() ?: return refuse("control_off")
                if (locked() && !unlocks) return refuse("locked")
                // Locked at the start and opened by the unlock flow (D-CP): open at the end, locked again unless taken
                // back.
                var unlocked = false
                var refusal: String? = null
                try {
                    barred(false)?.let {
                        return refuse(it)
                    }
                    watch() // the side key is a take-back from here, during the unlock too
                    var outcome = "ok"
                    if (locked()) {
                        outcome =
                            runCatching(unlock).getOrElse {
                                log("control: the unlock failed: ${it::class.simpleName}")
                                "locked"
                            }
                        // open after the flow (entered, or already: a face, Smart Lock, a swipe), or touched by an
                        // entry that threw
                        unlocked =
                            outcome == "entered" || outcome == "already" || runCatching(entered).getOrDefault(true)
                        if (ended()) throw Ended() // ended during the unlock: no take, straight to the releases
                        if (outcome != "entered" && outcome != "already") return refuse(outcome)
                    }
                    // Only Clark's own entry means nobody is there (D-J); open before any entry, the owner may be.
                    take(outcome != "entered", purpose)
                    barred(false)?.let {
                        return refuse(it)
                    }
                    if (locked()) return refuse("locked") // locked again meanwhile: never ok on a locked phone
                    holding = true
                    out(ControlReady(id, "ok"))
                    serve(Guarded(p))
                } catch (e: NoBorder) {
                    refusal = "no_border" // answered after the releases
                } catch (e: Exception) { // Ended, or an interrupted wait: the session's end; else a failure
                    if (!ended()) {
                        log(
                            "control: session failed: ${e::class.simpleName}"
                        ) // never the message: it may quote a value
                        runCatching { out(ControlEnded(id, "error")) }
                    }
                } finally {
                    over()
                    Thread.interrupted() // an end's interrupt must not cut the releases short
                    runCatching { release(reason == "taken_back") }
                        .onFailure { log("control: releasing the phone failed: ${it::class.simpleName}") }
                    if (unlocked && reason != "taken_back" && !locked()) {
                        runCatching(relock).onFailure {
                            log("control: locking the phone again failed: ${it::class.simpleName}")
                        }
                    }
                    refusal?.let { send(ControlReady(id, it)) }
                }
            } catch (e: Ended) {} finally {
                over() // whatever ended it: later messages go to no one
                reason?.let {
                    send(
                        if (refused) ControlReady(id, runCatching { barred(false) }.getOrNull() ?: "busy")
                        else ControlEnded(id, it)
                    )
                }
            }
        }

        private fun serve(p: Phone) {
            var last: Observation? = null
            var scale = 1.0 // of the last screenshot sent: click_at and drag come in its pixels
            while (true) {
                val m =
                    queue.poll(silentMs, TimeUnit.MILLISECONDS)
                        ?: throw IllegalStateException(
                            "the controller was silent for $silentMs ms"
                        ) // hung: `run` answers "error"
                if (m === END) return
                when (m) {
                    is Observe -> {
                        val shot = if (m.screenshot) p.screenshot() else null
                        val seen = p.read().copy(seq = m.seq, screenshot = shot != null)
                        last = seen
                        shot?.let { scale = it.scale }
                        out(seen)
                        shot?.let { sendFrame(m.seq, it.jpeg) }
                    }
                    is Act -> {
                        var result = runBatch(p, m.seq, toScreen(m.actions, scale), last ?: p.read(), settle)
                        val shot = if (m.actions.any { it.op == "look" }) p.screenshot() else null
                        shot?.let { scale = it.scale }
                        if (shot != null) result = result.copy(observation = result.observation.copy(screenshot = true))
                        val o = result.observation
                        last = Observation(o.app, o.host, o.nodes, o.screenshot, o.width, o.height, m.seq)
                        out(result)
                        shot?.let { sendFrame(m.seq, it.jpeg) }
                    }
                    else -> log("control: ${m::class.simpleName} ignored during a session")
                }
            }
        }

        private fun sendFrame(seq: Int, jpeg: ByteArray) {
            if (ended()) throw Ended()
            if (!frame(BinaryFrame.pack(BinaryFrame.SCREEN, seq.toLong(), jpeg))) {
                end(null)
                throw Ended()
            }
        }

        /** The phone, refusing everything once the session is ending; `sleep` (`wait`) is cut short by the end. */
        private inner class Guarded(private val p: Phone) : Phone by p {
            private fun <T> checked(block: () -> T): T {
                if (ended()) throw Ended()
                if (phone() !== p) throw IllegalStateException("the control service stopped")
                if (barred(true) != null) giveBack()
                return block()
            }

            override fun read() = checked { p.read() }

            override fun node(i: Int, op: String, text: String?) = checked { p.node(i, op, text) }

            override fun tap(x: Int, y: Int, times: Int) = checked { p.tap(x, y, times) }

            override fun longPress(x: Int, y: Int, ms: Int) = checked { p.longPress(x, y, ms) }

            override fun openLink(url: String) = checked { p.openLink(url) }

            override fun swipe(x: Int, y: Int, x2: Int, y2: Int) = checked { p.swipe(x, y, x2, y2) }

            override fun global(name: String) = checked { p.global(name) }

            override fun enter() = checked { p.enter() }

            override fun input(text: String, replace: Boolean, app: String?, part: String?) = checked {
                p.input(text, replace, app, part)
            }

            override fun openApp(name: String) = checked { p.openApp(name) }

            override fun screenshot() = checked { p.screenshot() }

            override fun sleep(ms: Long) = checked { if (ending.await(ms, TimeUnit.MILLISECONDS)) throw Ended() }
        }
    }

    private companion object {
        val END = Any()
    }
}
