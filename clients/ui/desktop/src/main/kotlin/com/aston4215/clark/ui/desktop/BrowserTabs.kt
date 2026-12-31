package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.unit.IntRect
import androidx.compose.ui.unit.roundToIntRect
import com.aston4215.clark.ui.MemoryStore
import com.aston4215.clark.ui.Store
import com.aston4215.clark.ui.WebSignIn
import com.aston4215.clark.ui.WebState
import com.aston4215.clark.ui.WebTab
import com.aston4215.clark.ui.WebTabs
import com.sun.jna.Native
import com.sun.jna.Pointer
import com.sun.jna.platform.win32.User32
import com.sun.jna.platform.win32.WinDef.HWND
import java.io.File
import java.net.URI
import java.util.concurrent.CompletableFuture
import java.util.concurrent.Executors
import kotlin.concurrent.thread
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.update
import org.eclipse.swt.SWT
import org.eclipse.swt.browser.Browser
import org.eclipse.swt.browser.BrowserFunction
import org.eclipse.swt.browser.CloseWindowListener
import org.eclipse.swt.browser.LocationAdapter
import org.eclipse.swt.browser.LocationEvent
import org.eclipse.swt.browser.OpenWindowListener
import org.eclipse.swt.browser.ProgressAdapter
import org.eclipse.swt.browser.ProgressEvent
import org.eclipse.swt.browser.TitleListener
import org.eclipse.swt.layout.FillLayout
import org.eclipse.swt.widgets.Display
import org.eclipse.swt.widgets.Shell

/**
 * The tabs of the Browser page (D-GD, board W-45). The owner's own tabs and the reports are Windows' WebView2 through
 * SWT, each a child window laid over the app's drawing where the page is; its profile is the app's own, so they share
 * no sign-in with Clark's browser. The tabs an Agent has open are pictures of that browser ([LiveTabs]). [insecure] (a
 * sign-in over plain http counts) is for the test.
 */
class BrowserTabs(private val store: Store = MemoryStore(), private val insecure: Boolean = false) : WebTabs {
    override val state = MutableStateFlow(WebState())
    val agents = LiveTabs(this)
    private var made = 0

    init {
        new()
    }

    private fun edit(id: String, change: (WebTab) -> WebTab) = state.update { s ->
        s.copy(tabs = s.tabs.map { if (it.id == id) change(it) else it })
    }

    private fun tab(id: String) = state.value.tabs.firstOrNull { it.id == id }

    @Synchronized private fun id() = "own-${++made}"

    private fun add(tab: WebTab, front: Boolean = false) = state.update { s ->
        // An empty new tab gives its place to what opens by itself.
        val rest =
            if (tab.url.isEmpty()) s.tabs
            else s.tabs.filterNot { it.id == s.current && it.url.isEmpty() && it.agent == null && it.problem == null }
        s.copy(tabs = rest + tab, current = tab.id, front = s.front + if (front) 1 else 0)
    }

    override fun new() = add(WebTab(id()))

    override fun select(id: String) = state.update { it.copy(current = id) }

    override fun close(id: String) {
        val tab = tab(id) ?: return
        if (tab.agent != null) agents.act(id, "close") else ui { webs.remove(id)?.dispose() }
        gone(setOf(id))
    }

    /** Takes tabs out; their neighbour is current then, and one new tab stays when none is left. */
    private fun gone(ids: Set<String>) {
        state.update { s ->
            val at = s.tabs.indexOfFirst { it.id == s.current }
            val rest = s.tabs.filter { it.id !in ids }
            s.copy(
                tabs = rest,
                signIns = s.signIns - ids,
                current = if (s.current in ids) rest.getOrNull(at.coerceAtMost(rest.size - 1))?.id else s.current,
            )
        }
        if (state.value.tabs.isEmpty()) new()
    }

    override fun go(id: String, address: String) {
        if (tab(id)?.agent != null) return agents.act(id, "go", address)
        edit(id) { it.copy(url = address, title = "", report = false, by = null, problem = null) }
        ui {
            webs[id]?.browser?.setUrl(ReportServer.open(address))
        } // without one yet, the page makes it with this address
    }

    override fun back(id: String) = if (tab(id)?.agent != null) agents.act(id, "back") else web(id) { it.back() }

    override fun forward(id: String) =
        if (tab(id)?.agent != null) agents.act(id, "forward") else web(id) { it.forward() }

    override fun reload(id: String) =
        if (tab(id)?.agent != null) agents.act(id, "reload")
        else {
            edit(id) { it.copy(problem = null) } // a page that did not open is made again
            web(id) { it.refresh() }
        }

    /**
     * The owner signed in to [site] by hand in tab [id]: the page asks whether to save it, unless told never to there.
     */
    internal fun signedIn(id: String, site: String, user: String?, password: String) {
        if (site !in never())
            state.update { s ->
                if (s.tabs.any { it.id == id }) s.copy(signIns = s.signIns + (id to WebSignIn(site, user, password)))
                else s
            }
    }

    private fun never() = store.read(NEVER)?.split(' ').orEmpty()

    override fun answered(id: String, never: Boolean) {
        val site = state.value.signIns[id]?.site
        if (never && site != null) store.write(NEVER, (never() + site).distinct().joinToString(" "))
        state.update { it.copy(signIns = it.signIns - id) }
    }

    /** Shows the report [file] made [by] an Agent in a tab of its own, the page in front; null, or why not. */
    fun report(file: File, by: String?): String? {
        if (!file.isAbsolute || !file.isFile || file.extension.lowercase() !in setOf("html", "htm", "pdf"))
            return "not an HTML or PDF file on this computer."
        val url = ReportServer.fileUrl(file)
        val open = state.value.tabs.firstOrNull { it.report && it.url == url }
        if (open == null) add(WebTab(id(), url = url, report = true, by = by), front = true)
        else { // shown again: the same tab, with what the file holds now
            state.update { it.copy(current = open.id, front = it.front + 1) }
            reload(open.id)
        }
        return null
    }

    /** What Clark's browser has open now, in place of what it had. A step for the owner brings its tab to the front. */
    internal fun agentTabs(now: List<WebTab>) {
        val ids = now.mapTo(HashSet()) { it.id }
        val before = state.value.tabs.filter { it.agent != null }
        state.update { s ->
            val asks = now.firstOrNull { n -> n.step != null && s.tabs.none { it.id == n.id && it.step != null } }
            s.copy(
                tabs =
                    s.tabs.map { t -> now.firstOrNull { it.id == t.id } ?: t } +
                        now.filter { n -> s.tabs.none { it.id == n.id } },
                current = asks?.id ?: s.current,
                front = s.front + if (asks != null) 1 else 0,
            )
        }
        before.map { it.id }.filter { it !in ids }.toSet().takeIf { it.isNotEmpty() }?.let(::gone)
    }

    @Composable
    override fun View(tab: WebTab, shown: Boolean, modifier: Modifier) {
        if (tab.agent != null) return agents.View(tab, shown, modifier)
        var at by remember { mutableStateOf<IntRect?>(null) }
        Box(modifier.onGloballyPositioned { at = it.boundsInWindow().roundToIntRect() })
        LaunchedEffect(tab.id, at, shown) { place(tab.id, at?.takeIf { shown && it.width > 0 && it.height > 0 }) }
        DisposableEffect(tab.id) { onDispose { place(tab.id, null) } }
    }

    // --- WebView2, on SWT's own thread

    private class Web(val box: Shell, val browser: Browser) {
        fun dispose() = box.dispose()
    }

    private val webs = HashMap<String, Web>() // SWT's thread only

    private fun web(id: String, use: (Browser) -> Unit) = ui { webs[id]?.browser?.let(use) }

    /** Lays the page of [id] at [at] (pixels of the main window), or hides it. */
    private fun place(id: String, at: IntRect?) {
        val window = if (at == null) null else HWND(Native.getWindowPointer(mainWindow ?: return))
        ui {
            val web =
                webs[id]?.takeUnless { it.box.isDisposed }
                    ?: if (at == null) return@ui
                    else {
                        val tab = tab(id) ?: return@ui
                        try {
                            make(id, window!!).also { it.browser.setUrl(ReportServer.open(tab.url)) }
                        } catch (e: Throwable) {
                            System.err.println("browser tab: $e")
                            edit(id) { it.copy(problem = "Windows' WebView2 runtime did not start.") }
                            return@ui
                        }
                    }
            val box = HWND(Pointer(web.box.handle))
            if (at == null) web.box.isVisible = false
            else {
                User32.INSTANCE.SetWindowPos(
                    box,
                    HWND(Pointer.NULL),
                    at.left,
                    at.top,
                    at.width,
                    at.height,
                    0x0010,
                ) // HWND_TOP, NOACTIVATE
                web.box.isVisible = true
            }
        }
    }

    private fun make(id: String, window: HWND): Web {
        val box = Shell.win32_new(display.get(), Pointer.nativeValue(window.pointer)) // a child window of the app's own
        try {
            box.isVisible = false
            box.layout = FillLayout()
            val browser = Browser(box, SWT.EDGE)
            fun where() = edit(id) { it.copy(back = browser.isBackEnabled, forward = browser.isForwardEnabled) }
            browser.addTitleListener(
                TitleListener { e ->
                    edit(id) { it.copy(title = e.title.takeIf { t -> t != it.url && "://" !in t }.orEmpty()) }
                    where()
                }
            )
            browser.addLocationListener(
                object : LocationAdapter() {
                    override fun changed(e: LocationEvent) {
                        if (!e.top || e.location.isNullOrEmpty() || e.location == "about:blank") return
                        val now = ReportServer.shown(e.location)
                        edit(id) { t -> t.copy(url = now, report = t.report && now.startsWith("file:")) }
                        where()
                    }
                }
            )
            browser.addOpenWindowListener(
                OpenWindowListener { e -> // a link to a new tab
                    val new = id()
                    e.browser = make(new, window).browser
                    add(WebTab(new, url = "about:blank"))
                }
            )
            Watch(id, browser)
            browser.addCloseWindowListener(CloseWindowListener { close(id) })
            return Web(box, browser).also { webs[id] = it }
        } catch (e: Throwable) {
            box.dispose()
            throw e
        }
    }

    /**
     * Sees the owner sign in on [browser]'s own page (not in a frame of another site), as live.py does for an Agent's
     * tab.
     */
    private inner class Watch(private val id: String, private val browser: Browser) {
        private var site = ""
        private var user: String? = null
        private var password: String? = null
        private var clean = 0
        private var until = 0L
        private var looking = false

        init {
            // The page can call it too: at worst it makes up a sign-in to itself, which the owner is asked about.
            object : BrowserFunction(browser, "clarkSignIn") {
                override fun function(arguments: Array<out Any?>): Any? {
                    typed(arguments.getOrNull(0) as? String, arguments.getOrNull(1) as? String)
                    return null
                }
            }
            browser.addProgressListener(
                object : ProgressAdapter() {
                    override fun completed(e: ProgressEvent) {
                        runCatching { browser.execute(TELL) }
                    }
                }
            )
        }

        private fun typed(name: String?, secret: String?) {
            val at = runCatching { URI(browser.url) }.getOrNull() ?: return
            if (
                at.scheme != "https" && !insecure ||
                    (name ?: secret) == null ||
                    (name?.length ?: 0) > 500 ||
                    (secret?.length ?: 0) > 500
            )
                return
            if (site != at.host) {
                site = at.host ?: return
                user = null
                password = null
            }
            user = name ?: user
            password = secret ?: password // a form in two pages: the user's name first
            clean = 0
            until = System.currentTimeMillis() + SIGN_IN_MS
            if (!looking && password != null) {
                looking = true
                browser.display.timerExec(LOOK_MS, ::look)
            }
        }

        private fun look() {
            val secret = password
            if (browser.isDisposed || secret == null || System.currentTimeMillis() > until) {
                password = null
                user = null
                looking = false
                return
            }
            // it runs other events while it waits, so [typed] may come in between; the script again, as a load may have
            // missed it
            val said = runCatching { browser.evaluate("$TELL $ASKED") }.getOrNull()
            if (browser.isDisposed) return
            if (said == "refused" && password === secret) password = null
            clean = if (said == "in" && password === secret) clean + 1 else 0
            if (password == null) looking = false
            else if (clean >= 2) {
                signedIn(id, site, user, secret)
                password = null
                user = null
                looking = false
            } else browser.display.timerExec(LOOK_MS, ::look)
        }
    }

    /** Runs [use] with the WebView2 of [id] on SWT's thread (for the test). */
    internal fun onUi(id: String, use: (Browser?) -> Unit) = ui { use(webs[id]?.browser) }

    private fun ui(run: () -> Unit) = calls.execute {
        runCatching { display.get().asyncExec(run) }.onFailure { System.err.println("browser tab: $it") }
    }

    private companion object {
        /** Sites, with spaces between, whose sign-ins are never asked about. */
        const val NEVER = "browser.never_save"
        const val LOOK_MS = 500
        const val SIGN_IN_MS = 600_000L // a two-step prompt may lie between the password and the site

        /** The fields of a sign-in: live.py's FIELDS, TYPED and ASKED, where they are explained. */
        const val FIELDS =
            """const seen = (e) => e.getClientRects().length > 0 && getComputedStyle(e).visibility !== 'hidden';
const all = [...document.querySelectorAll('input')].filter(seen);
const code = (e) => /one-time-code/.test(e.autocomplete) || /otp|passcode|verif|token|captcha/i.test(e.name + ' ' + e.id);
const shown = (e) => /(current|new)-password/.test(e.autocomplete) || /passw|pwd|\bpw\b/i.test(e.name + ' ' + e.id);
for (const e of all) if (e.type === 'password' || (e.type === 'text' && shown(e))) e.setAttribute('data-clark-password', '');
const secret = all.filter((e) => e.hasAttribute('data-clark-password') && !code(e));"""
        const val ASKED =
            "$FIELDS return document.readyState === 'loading' ? 'asked' : secret.length > 0 ? (window.clarkTyped ? 'asked' : 'refused') : all.some(code) ? 'asked' : 'in';"
        /** The call waits for the app, so it is made after the click or key, which need not wait then. */
        const val TELL =
            """if (!window.clarkTells && window.clarkSignIn) { window.clarkTells = true;
const tell = () => { $FIELDS
const typed = secret.filter((e) => e.value), last = typed[typed.length - 1];
const names = all.filter((e) => ['text', 'email', 'tel'].includes(e.type) && !e.hasAttribute('data-clark-password') && !code(e)
  && e.value && (!last || e.compareDocumentPosition(last) & Node.DOCUMENT_POSITION_FOLLOWING));
const named = names.filter((e) => /username|email/.test(e.autocomplete)), user = named[named.length - 1]
  || (last || names.some((e) => e.type === 'email') ? names[names.length - 1] : null);
if (last) window.clarkTyped = true;
const said = [user ? user.value : null, last ? last.value : null];
if (user || last) setTimeout(() => window.clarkSignIn(...said)); };
addEventListener('keydown', (e) => { if (e.isTrusted && e.key === 'Enter') tell(); }, true);
addEventListener('pointerdown', (e) => { if (e.isTrusted) tell(); }, true); }"""

        /** In order, and never on the caller's thread: SWT takes a moment to start. */
        val calls = Executors.newSingleThreadExecutor {
            thread(start = false, name = "clark-browser-calls", isDaemon = true) { it.run() }
        }
        val display: CompletableFuture<Display> by lazy {
            System.setProperty("org.eclipse.swt.browser.EdgeDataDir", File(clarkDir(), "webview").path)
            CompletableFuture<Display>().also { ready ->
                thread(name = "clark-browser", isDaemon = true) {
                    val d =
                        try {
                            Display()
                        } catch (e: Throwable) {
                            ready.completeExceptionally(e)
                            return@thread
                        }
                    ready.complete(d)
                    while (!d.isDisposed) try {
                        if (!d.readAndDispatch()) d.sleep()
                    } catch (e: Exception) {
                        System.err.println("browser tab: $e")
                    } // one page's failure ends no other tab
                }
            }
        }
    }
}
