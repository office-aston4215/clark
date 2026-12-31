package com.aston4215.clark.control

import com.aston4215.clark.Node
import java.net.URI

/**
 * One accessibility node as read (`ControlService` makes these from `AccessibilityNodeInfo`), before folding. `actions`
 * are `Action.op` names; `handle` is the live node the actions use (null in tests). Pure: the unit tests build these by
 * hand.
 */
class Raw(
    val role: String,
    val name: String,
    val value: String?,
    val password: Boolean,
    val states: List<String>,
    val rect: List<Int>,
    val rid: String?,
    val actions: List<String>,
    val children: List<Raw> = emptyList(),
    val handle: Any? = null,
)

/** Class names to the roles the Windows tree uses (uia.py ROLES); any other class is its simple name, lower case. */
private val ROLES =
    mapOf(
        "Button" to "button",
        "ImageButton" to "button",
        "EditText" to "edit",
        "TextView" to "text",
        "CheckBox" to "checkbox",
        "Switch" to "checkbox",
        "ToggleButton" to "checkbox",
        "RadioButton" to "radiobutton",
        "ImageView" to "image",
        "ListView" to "list",
        "GridView" to "list",
        "RecyclerView" to "list",
        "ScrollView" to "pane",
        "HorizontalScrollView" to "pane",
        "Spinner" to "combobox",
        "SeekBar" to "slider",
        "ProgressBar" to "progressbar",
        "TabWidget" to "tab",
        "WebView" to "webview",
    )

fun role(className: String?, editable: Boolean): String {
    if (editable) return "edit"
    val simple = className?.substringAfterLast('.')?.takeIf { it.isNotEmpty() } ?: return "custom"
    return ROLES[simple] ?: simple.lowercase()
}

/** As tree.py `_kept`: a node with no name, value or action is folded into its parent. */
private fun kept(r: Raw) = r.name.isNotEmpty() || !r.value.isNullOrEmpty() || r.actions.isNotEmpty() || r.password

/**
 * The kept nodes in document order, each parented to its nearest kept ancestor; and the `handle` of each (node `i`'s is
 * `handles[i]`). A password node has the `password` state and no value.
 */
fun toNodes(roots: List<Raw>): Pair<List<Node>, List<Any?>> {
    val nodes = mutableListOf<Node>()
    val handles = mutableListOf<Any?>()
    val stack = ArrayDeque(roots.reversed().map { it to null as Int? })
    while (stack.isNotEmpty()) {
        val (r, parent) = stack.removeLast()
        var under = parent
        if (kept(r)) {
            under = nodes.size
            val states = if (r.password) r.states.filter { it != "password" } + "password" else r.states
            nodes +=
                Node(under, parent, r.role, r.name, if (r.password) null else r.value, states, r.rect, r.rid, r.actions)
            handles += r.handle
        }
        for (c in r.children.reversed()) stack.addLast(c to under)
    }
    return nodes to handles
}

/**
 * The address bar of each browser whose address is read (credentials.py BROWSERS on Android), by view id; the Clark
 * Prototype's ids.
 */
val URL_BARS =
    mapOf(
        "com.android.chrome" to "com.android.chrome:id/url_bar",
        "com.sec.android.app.sbrowser" to "com.sec.android.app.sbrowser:id/location_bar_edit_text",
        // Firefox: R.id.mozac_browser_toolbar_url_view is the display toolbar's URL view (android-components
        // browser-toolbar OriginView.kt). Edge and Brave are Chromium: `url_bar` is Chromium's own id (chrome/android
        // res/layout/url_bar.xml); Brave's layouts do not override it, Edge's source is closed: the owner demo confirms
        // both.
        "org.mozilla.firefox" to "org.mozilla.firefox:id/mozac_browser_toolbar_url_view",
        "com.microsoft.emmx" to "com.microsoft.emmx:id/url_bar",
        "com.brave.browser" to "com.brave.browser:id/url_bar",
    )

/**
 * The host in `app`'s address bar; null when `app` is not a browser or the bar is not found. A node inside a web view
 * is never the bar: a page can give an element the bar's view id.
 */
fun host(roots: List<Raw>, app: String): String? {
    val bar = URL_BARS[app] ?: return null
    val stack = ArrayDeque(roots)
    while (stack.isNotEmpty()) {
        val r = stack.removeLast()
        if (r.role == "webview") continue
        if (r.rid == bar) return hostOf(r.value ?: r.name)
        stack.addAll(r.children)
    }
    return null
}

/** As act.py's address: the bar shows `a.com/path` without a scheme; text that is no address gives null. */
fun hostOf(text: String): String? {
    if (text.isBlank()) return null
    return runCatching { URI(if ("://" in text) text else "https://$text").host?.lowercase() }.getOrNull()
}
