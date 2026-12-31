package com.aston4215.clark.control

import com.aston4215.clark.ActResult
import com.aston4215.clark.Action
import com.aston4215.clark.LONG_PRESS_MS
import com.aston4215.clark.Node
import com.aston4215.clark.Observation
import com.aston4215.clark.Snapshot
import com.aston4215.clark.Typed
import com.aston4215.clark.URL_ILLEGAL
import com.aston4215.clark.WAIT_TEXT_POLL_MS

/**
 * What the executor does on the phone: `ControlService` for real, a fake in tests. Node indices are those of the last
 * `read`. Every method returning Boolean answers whether it was done.
 */
interface Phone {
    /** The active app's window, system windows and the keyboard; `seq` is 0, the caller sets it. */
    fun read(): Observation

    /** The active window's package. */
    fun app(): String

    /** The host in the active browser's address bar; null when it is no browser or the bar cannot be read. */
    fun address(): String?

    /** Whether node `i` is in the active app's window (not the keyboard, a system window or another app). */
    fun inApp(i: Int): Boolean

    /** Clark's own app is in front, is the target's, or is the app's window under one of the points. */
    fun own(i: Int?, points: List<Pair<Int, Int>>): Boolean

    /** `performAction`: click, long_click, focus, set_text, expand, select, scroll_<up|down|left|right>. */
    fun node(i: Int, op: String, text: String? = null): Boolean

    fun tap(x: Int, y: Int, times: Int = 1): Boolean

    /** A press held `ms` milliseconds at (x, y). */
    fun longPress(x: Int, y: Int, ms: Int): Boolean

    /** Opens an http or https URL in the default handler (`ACTION_VIEW`); the scheme is checked by the caller. */
    fun openLink(url: String): Boolean

    fun swipe(x: Int, y: Int, x2: Int, y2: Int): Boolean

    /** back, home, recents or notifications. */
    fun global(name: String): Boolean

    /** The keyboard's enter on the input-focused field. */
    fun enter(): Boolean

    /**
     * `text` into the input-focused field, replacing its text or at its cursor; false without one, or when `app` is
     * given and the field is in another package. With a credential `part`, the live field must be a password field
     * exactly when the part is the password, else it throws `FieldRefused` and types nothing.
     */
    fun input(text: String, replace: Boolean, app: String?, part: String? = null): Boolean

    fun openApp(name: String): Boolean

    fun sleep(ms: Long)

    /**
     * A JPEG of the screen, its long edge at most SCREENSHOT_EDGE; null when the system refused one (a secure window).
     */
    fun screenshot(): Shot?
}

/** The screenshot's long edge at most (as Windows' 1280 px wide): `scale` = screenshot px / screen px. */
const val SCREENSHOT_EDGE = 1280

class Shot(val jpeg: ByteArray, val scale: Double)

/**
 * control.py `to_screen`: screenshot pixels to screen pixels for `click_at` and `drag` (screen = screenshot / scale).
 */
fun toScreen(actions: List<Action>, scale: Double): List<Action> =
    if (scale == 1.0) actions
    else
        actions.map { a ->
            fun s(v: Int?) = v?.let { Math.round(it / scale).toInt() }
            if (a.op == "click_at" || a.op == "drag" || a.op == "long_press")
                a.copy(x = s(a.x), y = s(a.y), x2 = s(a.x2), y2 = s(a.y2))
            else a
        }

/** Python `isprintable` also refuses format, unassigned and private-use characters. */
private val NOT_PRINTABLE = setOf(Character.FORMAT, Character.UNASSIGNED, Character.PRIVATE_USE)

/** act.py `link_ok`: an http or https URL with a host, printable, no white space and no `URL_ILLEGAL` character. */
fun linkOk(url: String?): Boolean =
    url != null &&
        url.none {
            it.isISOControl() ||
                it.isWhitespace() ||
                Character.isSpaceChar(it) ||
                Character.getType(it).toByte() in NOT_PRINTABLE ||
                it in URL_ILLEGAL
        } &&
        Regex("(?i)https?://[^/?#]+.*").matches(url)

/** An action refused with a fixed reason; `runBatch` stops `failed` and shows the message as the detail. */
class ActionRefused(message: String) : Exception(message)

const val OWN_APP = "Clark's own app is not opened by Clark here: it would open the microphone"

/** `open_app` never opens Clark's own app: its settings are the owner's, and on the watch opening it opens a talk. */
fun refuseOwn(app: String, own: String, watch: Boolean) {
    if (app == own) throw ActionRefused(if (watch) OWN_APP else "Clark will not open_app its own app")
}

private val WINDOW_OPS = setOf("focus", "minimize", "maximize", "restore", "close", "move", "resize")

/**
 * act.py `_shown_text`: a node's name, and its value unless the model could have typed it (role edit or a set_text
 * action) or it is a password.
 */
private fun shownText(n: Node): String =
    if (n.role == "edit" || "set_text" in n.actions || "password" in n.states || n.value == null) n.name
    else n.name + "\n" + n.value

/**
 * act.py `_wait_text`: reads the screen every `WAIT_TEXT_POLL_MS` until a node's name or value holds `text`, for at
 * most `seconds` (the phone's `sleep` is cut short by the session's end).
 */
private fun waitText(phone: Phone, text: String, seconds: Double): Boolean {
    val end = System.nanoTime() + (seconds * 1e9).toLong()
    while (true) {
        if (phone.read().nodes.any { shownText(it).contains(text, true) }) return true
        if (System.nanoTime() >= end) return false
        phone.sleep(WAIT_TEXT_POLL_MS.toLong())
    }
}

/**
 * The browsers whose address bar is read, credentials.py BROWSERS (both platforms: the shared rule's cases name both).
 */
val BROWSERS =
    setOf(
        "chrome.exe",
        "msedge.exe",
        "firefox.exe",
        "brave.exe",
        "opera.exe",
        "vivaldi.exe",
        "com.android.chrome",
        "com.sec.android.app.sbrowser",
        "org.mozilla.firefox",
        "com.microsoft.emmx",
        "com.brave.browser",
    )

/** credentials.py `site_allowed`; contracts/device/site_cases.json holds the cases both sides pass. */
fun siteAllowed(host: String?, app: String, apps: List<String>, sites: List<String>): String =
    when {
        app !in BROWSERS && app in apps -> "ok"
        app in BROWSERS && host == null -> "site_unknown"
        host != null && sites.any { host == it || host.endsWith(".$it") } -> "ok"
        else -> "wrong_site"
    }

/**
 * act.py `field_ok`: a password goes only into a password field; a user name or code never does. No node: only a
 * password is refused (a field not known to be one).
 */
fun fieldOk(node: Node?, part: String): Boolean =
    if (part == "password") node != null && "password" in node.states else node == null || "password" !in node.states

/** The node holding the keyboard focus, null when none. */
fun focusedNode(nodes: List<Node>): Node? = nodes.firstOrNull { "focused" in it.states }

/** Typing refused because the field that would take it is of the wrong kind; `runBatch` stops `wrong_field`. */
class FieldRefused(part: String) : SecurityException(fieldDetail(part))

fun fieldDetail(part: String) =
    if (part == "password") "the password goes only into a password field"
    else "a $part never goes into a password field"

/**
 * act.py `keypad_ok`: whether a keypad entry may run with `node` holding the keyboard focus. Refused while a field that
 * would show the value has it: the key presses would land in it. A PIN screen has no focused field at all, which is why
 * `fieldOk` (it refuses a password without one) cannot decide this.
 */
fun keypadOk(node: Node?): Boolean =
    node == null || "password" in node.states || !(node.role == "edit" || "set_text" in node.actions)

/**
 * act.py `_digit_key`, Unlock.kt `digitKey` on the sent tree: a key named "5", or "5 JKL" with its letters, never "56".
 * `name` holds a key's content-description, else its text (ControlService `raw`).
 */
private fun digitKey(n: Node, d: Char) =
    "click" in n.actions &&
        n.name.trim().let { s ->
            s.firstOrNull() == d && (s.length == 1 || s[1] !in '0'..'9')
        }

/**
 * act.py `digit_keys`: a whole 0-9 keypad on this screen, digit -> the one element that presses it; null when any digit
 * has no key or more than one, so a pad is never guessed at (Unlock.kt `bouncer` reads the lock screen's so).
 */
fun digitKeys(nodes: List<Node>): Map<Char, Int>? {
    val keys = ('0'..'9').associateWith { d -> nodes.filter { digitKey(it, d) } }
    return if (keys.values.all { it.size == 1 }) keys.mapValues { it.value.single().i } else null
}

/** After each key, as the phone unlock's PIN_DIGIT_MS: a pad that redraws (a scrambled one) is read again after it. */
const val KEYPAD_DIGIT_MS = 200L
const val NO_KEYPAD = "the screen has no number keypad" // never says which digit is missing
const val KEYPAD_DIGITS = "a keypad presses digit keys only"
const val KEYPAD_MOVED = "the app in front changed during the keypad entry"
const val KEYPAD_NEEDS_CREDENTIAL = "keypad enters a stored credential only"

/**
 * act.py `_enter_keypad`: press `typed.value` on the screen's own number keypad, one key per digit. The screen is read
 * again before every key, so a scrambled pad laid out anew for each press is still followed, and the site and the
 * focused field are checked again with it: the rest of the value never lands in an app that came to the front
 * mid-entry. Nothing this throws or hands to `Phone` holds a digit of the value.
 */
private fun enterKeypad(phone: Phone, typed: Typed?) {
    if (typed == null) throw ActionRefused(KEYPAD_NEEDS_CREDENTIAL)
    if (typed.value.isEmpty() || typed.value.any { it !in '0'..'9' }) throw ActionRefused(KEYPAD_DIGITS)
    for (d in typed.value) {
        val nodes = phone.read().nodes
        if (siteAllowed(phone.address(), phone.app(), typed.apps, typed.sites) != "ok")
            throw ActionRefused(KEYPAD_MOVED)
        if (!keypadOk(focusedNode(nodes))) throw FieldRefused(typed.part)
        // the active app's own keys only: an app with an overlay permission can draw a whole pad over this one
        val key = digitKeys(nodes.filter { phone.inApp(it.i) })?.getValue(d) ?: throw ActionRefused(NO_KEYPAD)
        need(phone.node(key, "click"), "keypad") // a plain press: no value reaches the phone
        phone.sleep(KEYPAD_DIGIT_MS)
    }
}

/** As act.py `app_name_ok`: a package name or an app's label; no path, no URL, no `..`. */
fun appNameOk(name: String?): Boolean =
    !name.isNullOrEmpty() && ".." !in name && Regex("[\\p{L}\\p{N}_ .+\\-]+").matches(name)

/** tree.py `Locator`: how an element is found again. */
data class Locator(val role: String, val name: String, val rid: String?, val path: List<String>)

private fun path(byI: Map<Int, Node>, node: Node): List<String> {
    val path = mutableListOf(node.role)
    var n = node
    while (n.parent != null) {
        n = byI.getValue(n.parent)
        path += n.role
    }
    return path.reversed()
}

fun locator(nodes: List<Node>, i: Int): Locator {
    val byI = nodes.associateBy { it.i }
    val n = byI.getValue(i)
    return Locator(n.role, n.name, n.rid, path(byI, n))
}

/** tree.py `find`: every match of the first rule that matches anything (rid, role and name, role and path). */
fun find(nodes: List<Node>, loc: Locator): List<Int> {
    val byI = nodes.associateBy { it.i }
    val rules =
        listOf<(Node) -> Boolean>(
            { loc.rid != null && it.rid == loc.rid },
            { it.role == loc.role && it.name == loc.name },
            { it.role == loc.role && path(byI, it) == loc.path },
        )
    for (rule in rules) {
        val hits = nodes.filter(rule).map { it.i }
        if (hits.isNotEmpty()) return hits
    }
    return emptyList()
}

fun snapshot(o: Observation) = Snapshot(o.app, o.host, o.nodes, o.screenshot, o.width, o.height)

/**
 * act.py `_scrub`: blank every value holding a typed value, and every typed target's: a field can echo it. A name
 * holding it goes too: a PIN screen shows what it took in a plain element, whose text `toNodes` reports as the name and
 * never as a value, so a value-only scrub would hand it to the model.
 */
private fun scrub(snap: Snapshot, secrets: List<String>, targets: List<Int>) =
    snap.copy(
        nodes =
            snap.nodes.map { n ->
                var out = n
                if (n.value != null && (n.i in targets || secrets.any { it in n.value })) out = out.copy(value = null)
                if (secrets.any { it in n.name }) out = out.copy(name = "")
                out
            }
    )

/**
 * act.py `run_batch`: `actions` in order, stopping at the first that cannot run safely; observes once at the end.
 * `last` is the observation the indices refer to. A typed value goes only to `Phone`: it is in no result or detail.
 */
fun runBatch(
    phone: Phone,
    seq: Int,
    actions: List<Action>,
    last: Observation,
    settle: Settle = Settle.NONE,
): ActResult {
    var changed = false
    var done = 0
    var stop: String? = null
    var detail: String? = null
    val secrets = actions.mapNotNull { a -> a.typed?.value?.takeIf { it.isNotEmpty() } }
    val typedLocs = actions.filter { it.typed != null && it.target != null }.map { locator(last.nodes, it.target!!) }
    for (a in actions) {
        // the session ended during the last action (a binder call ignores the interrupt): nothing more runs
        if (Thread.currentThread().isInterrupted) throw InterruptedException()
        var n: Node? = null
        if (a.target != null) {
            val fresh = phone.read()
            val hits = find(fresh.nodes, locator(last.nodes, a.target))
            if (hits.isEmpty()) {
                stop = "not_found"
                detail = "target ${a.target} is gone"
                break
            }
            if (hits.size > 1 && a.target !in hits) {
                stop = "not_found"
                detail = "target ${a.target} is ambiguous"
                break
            }
            n = fresh.nodes.first { it.i == (if (a.target in hits) a.target else hits[0]) }
            if (a.expect != null && (n.role != a.expect.role || n.name != a.expect.name)) {
                stop = "mismatch"
                detail = "target ${a.target} is now ${n.role} \"${n.name}\""
                break
            }
        }
        if (a.typed != null) {
            val verdict = siteAllowed(phone.address(), phone.app(), a.typed.apps, a.typed.sites)
            if (verdict != "ok") {
                stop = verdict
                detail = "typing refused: $verdict"
                break
            }
            // a keypad has no field to check here: it checks the focus itself, before every key
            if (a.op != "keypad" && !fieldOk(n ?: focusedNode(phone.read().nodes), a.typed.part)) {
                stop = "wrong_field"
                detail = fieldDetail(a.typed.part)
                break
            }
        }
        if (a.op == "open_app" && !appNameOk(a.app)) {
            stop = "failed"
            detail = "app name refused"
            break
        }
        try {
            if (a.op == "wait_text") {
                val text = a.text?.takeIf { it.isNotEmpty() } ?: throw ActionRefused("wait_text needs text")
                val seconds = a.seconds ?: throw ActionRefused("wait_text needs seconds")
                if (!waitText(phone, text, seconds)) {
                    stop = "not_found"
                    detail = "text did not appear within ${seconds.toString().removeSuffix(".0")} s"
                    break
                }
            } else perform(phone, n, a)
        } catch (e: InterruptedException) {
            throw e
        } catch (e: ActionRefused) {
            stop = "failed"
            detail = e.message
            break
        } catch (e: FieldRefused) {
            stop = "wrong_field"
            detail = e.message
            break
        } catch (e: Exception) { // any other failure of the input layer stops the batch
            stop = "failed"
            detail = if (a.typed != null) e::class.simpleName else "${e::class.simpleName}: ${e.message}"
            break
        }
        done++
        if (a.op in CHANGES_SCREEN) {
            changed = true
            settle.wait(SETTLE_QUIET_MS, SETTLE_MAX_MS)
        }
    }
    if (changed) settle.wait(SETTLE_FINAL_QUIET_MS, SETTLE_FINAL_MAX_MS) // the screen the model sees is the settled one
    var snap = snapshot(phone.read())
    if (secrets.isNotEmpty() || typedLocs.isNotEmpty())
        snap = scrub(snap, secrets, typedLocs.flatMap { find(snap.nodes, it) })
    return ActResult(seq, done, stop, detail, snap)
}

/** Typed text only into the active app on an allowed site, and into a target in that app; checked again after a tap. */
private fun checkTyped(phone: Phone, a: Action, n: Node?) {
    val t = a.typed ?: return
    if (siteAllowed(phone.address(), phone.app(), t.apps, t.sites) != "ok") throw SecurityException("typing refused")
    if (n != null && !phone.inApp(n.i)) throw SecurityException("target is not in the active app")
    // the field that takes the text: the target, else (after a focusing tap) the focused node
    if (!fieldOk(n ?: focusedNode(phone.read().nodes), t.part)) throw FieldRefused(t.part)
}

private fun need(done: Boolean, op: String) {
    if (!done) throw IllegalStateException("$op was not performed")
}

/** The longest `long_press`: `ms` is the model's, and the owner waits it out. */
const val LONG_PRESS_MAX_MS = 10_000

/** What leaves the app in front, so it runs over Clark's own too. */
private val LEAVES = setOf("home", "open_app", "open_link", "wait", "look")
private val LEAVING_KEYS = setOf("home", "recents", "notifications")

/** desktop.py `_refuse_own`: Clark never operates Clark; its Approve buttons and settings are the owner's. */
private fun refuseOwn(phone: Phone, n: Node?, a: Action) {
    if (a.op in LEAVES || a.op in WINDOW_OPS || (a.op == "key" && a.keys?.lowercase() in LEAVING_KEYS)) return
    val center = n?.rect?.let { (l, t, r, b) -> (l + r) / 2 to (t + b) / 2 }
    fun point(x: Int?, y: Int?) = if (x != null && y != null) x to y else null
    if (phone.own(n?.i, listOfNotNull(center, point(a.x, a.y), point(a.x2, a.y2)))) {
        throw ActionRefused("Clark will not ${a.op} its own app")
    }
}

/** One action: `performAction` first, a gesture at the bounds' center as the fallback. */
fun perform(phone: Phone, n: Node?, a: Action) {
    refuseOwn(phone, n, a)
    val text = a.typed?.value ?: a.text ?: ""
    if (a.op != "keypad") checkTyped(phone, a, n) // the keypad checks the site and the focus before every key instead
    val only = if (a.typed != null) phone.app() else null // the package the typed value may go to
    fun target() = n ?: throw IllegalArgumentException("${a.op} needs a target")
    fun cx() = (target().rect[0] + target().rect[2]) / 2
    fun cy() = (target().rect[1] + target().rect[3]) / 2
    fun nodeOrTap(op: String) = need(phone.node(target().i, op) || phone.tap(cx(), cy()), a.op)
    when (a.op) {
        "click",
        "toggle" -> nodeOrTap("click")
        "expand" -> nodeOrTap("expand")
        "select" -> nodeOrTap("select")
        "double_click" -> need(phone.tap(cx(), cy(), 2), a.op)
        "right_click" -> need(phone.node(target().i, "long_click") || phone.longPress(cx(), cy(), LONG_PRESS_MS), a.op)
        "scroll" -> {
            val dir = a.direction ?: "down"
            val (l, t, r, b) = target().rect
            val (dx, dy) =
                when (dir) { // the finger moves against the direction the content scrolls in
                    "down" -> 0 to -(b - t) / 4
                    "up" -> 0 to (b - t) / 4
                    "right" -> -(r - l) / 4 to 0
                    "left" -> (r - l) / 4 to 0
                    else -> throw IllegalArgumentException("unknown direction $dir")
                }
            need(phone.node(target().i, "scroll_$dir") || phone.swipe(cx() - dx, cy() - dy, cx() + dx, cy() + dy), a.op)
        }
        "set_text" ->
            if (!phone.node(target().i, "set_text", text)) {
                need(phone.tap(cx(), cy()), a.op)
                checkTyped(phone, a, n)
                need(phone.input(text, replace = true, app = only, part = a.typed?.part), a.op)
            }
        "type" -> {
            if (n != null) {
                need(phone.node(n.i, "focus") || phone.tap(cx(), cy()), a.op)
                checkTyped(phone, a, n)
            }
            need(phone.input(text, replace = false, app = only, part = a.typed?.part), a.op)
        }
        "keypad" -> enterKeypad(phone, a.typed)
        "key" ->
            when (val key = a.keys?.lowercase()) {
                "enter" -> need(phone.enter(), a.op)
                "back",
                "home",
                "recents",
                "notifications" -> need(phone.global(key), a.op)
                else -> throw IllegalArgumentException("unknown key $key") // a phone has no keyboard shortcuts
            }
        "click_at" -> need(phone.tap(a.x ?: 0, a.y ?: 0), a.op)
        "drag" -> need(phone.swipe(a.x ?: 0, a.y ?: 0, a.x2 ?: 0, a.y2 ?: 0), a.op)
        "open_app" -> need(appNameOk(a.app) && phone.openApp(a.app!!), a.op)
        "back",
        "home" -> need(phone.global(a.op), a.op)
        "long_press" ->
            need(
                phone.longPress(
                    a.x ?: n?.let { cx() } ?: throw IllegalArgumentException("long_press needs a target or x and y"),
                    a.y ?: n?.let { cy() } ?: throw IllegalArgumentException("long_press needs a target or x and y"),
                    minOf(a.ms ?: LONG_PRESS_MS, LONG_PRESS_MAX_MS),
                ),
                a.op,
            )
        "open_link" -> {
            if (!linkOk(a.url)) throw ActionRefused("open_link takes http and https URLs only")
            need(phone.openLink(a.url!!), a.op)
        }
        in WINDOW_OPS -> throw ActionRefused("window actions are Windows only")
        "wait" -> phone.sleep((a.ms ?: 0).toLong())
        "look" -> {} // the session attaches the screenshot after the batch
        else -> throw IllegalArgumentException("${a.op} is not supported on Android yet")
    }
}
