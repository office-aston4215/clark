package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.boundsInWindow
import androidx.compose.ui.layout.onGloballyPositioned
import androidx.compose.ui.platform.ClipEntry
import androidx.compose.ui.platform.Clipboard
import androidx.compose.ui.platform.ClipboardManager
import androidx.compose.ui.platform.LocalClipboard
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.NativeClipboard
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.roundToIntRect
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.WindowPosition
import androidx.compose.ui.window.WindowState
import androidx.compose.ui.window.rememberWindowState
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.rememberLifecycleOwner
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ChatState
import com.aston4215.clark.ui.OkHttpConnector
import com.aston4215.clark.ui.PORT
import com.aston4215.clark.ui.StopSwitch
import com.aston4215.clark.ui.TUNNEL_URL
import com.aston4215.clark.ui.Token
import com.aston4215.clark.ui.TokenSource
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.WindowChrome
import com.aston4215.clark.ui.mainHost
import java.awt.Dimension
import java.io.File
import java.net.InetSocketAddress
import java.net.Socket
import kotlin.concurrent.thread
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long

/** ui-api accepts connections on this computer: Clark runs here. */
fun answersHere(): Boolean = runCatching {
    Socket().use { it.connect(InetSocketAddress("127.0.0.1", PORT), 300) }
}
    .isSuccess

/**
 * ui-api directly when its port answers here (this is the Main Computer), else through the tunnel: the same listener
 * either way. Asked on each connection attempt: right after sign-in the supervisor's ui-api is not listening yet.
 */
fun serverUrl(): String = if (answersHere()) "ws://127.0.0.1:$PORT/ui" else tunnelUrl(File(clarkDir(), "device.json"))

/** The app reaches the Main PC this computer signed in to, else the one compiled in. */
fun tunnelUrl(linked: File): String = linkUrl(linked)?.let { "wss://${mainHost(it)}/ui" } ?: TUNNEL_URL

/** The Main PC [linked] names, for telling a change; "" when it names none over the internet. */
private fun linkedTo(linked: File = File(clarkDir(), "device.json")): String = linkUrl(linked).orEmpty()

/** A token from `python -m clark.device ui-token` (this computer's device session, which the app shares). */
class PythonTokens(
    private val python: String,
    private val linked: File = File(clarkDir(), "device.json"),
    private val tasks: () -> List<String> = ::registeredTasks,
) : TokenSource {
    /**
     * The last token read: a reconnect (a wake, Try again) reuses it while it has well over the client's refresh margin
     * (60 s) left, so it neither starts Python nor spends the refresh token.
     */
    @Volatile private var cached: Pair<String, Token>? = null // with the Main PC it was read for

    override suspend fun token(): Token =
        cached
            ?.takeIf { it.first == linkedTo(linked) }
            ?.second
            ?.takeIf { it.expiresAt - System.currentTimeMillis() / 1000 > 120 }
            ?: withContext(Dispatchers.IO) { read() }

    /** ui-token refused: no session (`Not signed in`) or a refresh token the server turned down (`Refresh refused`). */
    class Refused(message: String) : Exception(message)

    fun read(): Token {
        val main = linkedTo(linked)
        val process = ProcessBuilder(python, "-m", "clark.device", "ui-token").start()
        val err = StringBuilder()
        val drain = thread(isDaemon = true) { err.append(process.errorStream.bufferedReader().readText()) }
        val out = process.inputStream.bufferedReader().readText()
        val code = process.waitFor()
        drain.join()
        System.err.print(err)
        if (code != 0) {
            if ("Not signed in" in err || "Refresh refused" in err)
                throw Refused("ui-token: sign this computer in again")
            error("ui-token failed (exit code $code)")
        }
        val o = Json.parseToJsonElement(out).jsonObject
        return Token(
                o.getValue("access_token").jsonPrimitive.content,
                o.getValue("expires_at").jsonPrimitive.long,
                o.getValue("device_id").jsonPrimitive.content,
            )
            .also { cached = main to it }
    }

    /**
     * Set up when the environment is installed and this computer is signed in. Only ui-token's own refusal means signed
     * out: any other failure (offline at Windows sign-in, the server unreachable) counts as signed in when
     * `device.json` is there (clark.device link.config_path, written by the sign-in), and the client retries. And its
     * scheduled task is registered, setup's last step: without it nothing runs Clark here.
     */
    fun isSetUp(install: Installation): Boolean =
        install.python.isFile &&
            tasks().isNotEmpty() &&
            try {
                read()
                true
            } catch (_: Refused) {
                false
            } catch (e: Exception) {
                System.err.println("ui-token: $e")
                linked.isFile
            }
}

/**
 * The frameless window's caption (owner decision 2026-12-20: the app draws its caption buttons); Windows moves,
 * maximizes and snaps it through [WindowFrame], which hit-tests the areas recorded here (window pixels).
 */
private class Chrome(private val state: WindowState, private val frame: WindowFrame, private val exit: () -> Unit) :
    WindowChrome {
    @Composable
    override fun DragArea(modifier: Modifier, content: @Composable () -> Unit) {
        val key = remember { Any() }
        DisposableEffect(key) { onDispose { frame.drag.remove(key) } }
        Box(modifier.onGloballyPositioned { frame.drag[key] = it.boundsInWindow().roundToIntRect() }) { content() }
    }

    @Composable
    override fun MaximizeArea(modifier: Modifier, content: @Composable () -> Unit) {
        DisposableEffect(Unit) { onDispose { frame.maxButton = null } }
        // Windows owns the pointer over it (Snap Layouts): its hover comes from the frame, not from Compose.
        Box(
            modifier
                .onGloballyPositioned { frame.maxButton = it.boundsInWindow().roundToIntRect() }
                .background(if (frame.maxHover.value) C.tint2 else Color.Transparent)
        ) {
            content()
        }
    }

    override val maximized: Boolean
        get() = frame.maximized.value

    override fun minimize() {
        state.isMinimized = true
    }

    override fun toggleMaximize() = frame.toggleMaximize()

    override fun close() = exit()
}

/**
 * Windows refuses the clipboard while another program holds it ("cannot open system clipboard"); unhandled, that closed
 * the window and left its UI dead. A paste or copy then tries a few times, and else does nothing.
 */
private suspend fun <T> retried(fallback: T, block: suspend () -> T): T {
    repeat(5) { attempt ->
        try {
            return block()
        } catch (_: IllegalStateException) {
            delay(50L * (attempt + 1))
        }
    }
    return fallback
}

private class RetryingClipboard(private val inner: Clipboard) : Clipboard {
    override suspend fun getClipEntry(): ClipEntry? = retried(null) { inner.getClipEntry() }

    override suspend fun setClipEntry(clipEntry: ClipEntry?) = retried(Unit) { inner.setClipEntry(clipEntry) }

    override val nativeClipboard: NativeClipboard
        get() = inner.nativeClipboard
}

@Suppress("DEPRECATION")
private class QuietClipboardManager(private val inner: ClipboardManager) : ClipboardManager {
    override fun setText(annotatedString: AnnotatedString) {
        runCatching { inner.setText(annotatedString) }
    }

    override fun getText(): AnnotatedString? = runCatching { inner.getText() }.getOrNull()
}

@Suppress("DEPRECATION")
@Composable
private fun SafeClipboard(content: @Composable () -> Unit) =
    CompositionLocalProvider(
        LocalClipboard provides RetryingClipboard(LocalClipboard.current),
        LocalClipboardManager provides QuietClipboardManager(LocalClipboardManager.current),
        content = content,
    )

/**
 * `--background`: no window at start (sign-in starts the app so); the tray and the overlay cards (Shell.kt). `--chat`,
 * `--approval`: there (a click on a toast while the app was not running, toast.py `open_app`).
 */
fun main(args: Array<String>) {
    if (installerMain(args)) return // --install, --uninstall: Installer.kt
    val place = PLACES.firstOrNull { "--$it" in args }
    if (handOff(place = place)) return // Clark runs already: it shows its window
    val install = Installation.find()
    val tokens = PythonTokens(install.python.path)
    // No role: the installer never set this computer up. Unless it is signed in all the same (set up before the role
    // file), its setup steps open instead of the app; ui-token runs here only then, and once.
    val early = if (roleFile().isFile) null else tokens.isSetUp(install)
    if (early == false) {
        installerMain(arrayOf("--setup"))
        return
    }
    var setUp = false
    val store = DesktopUiStore()
    val client by lazy {
        UiClient(
                OkHttpConnector(::serverUrl, { linkedTo() }),
                tokens,
                CoroutineScope(SupervisorJob() + Dispatchers.Default),
            )
            .also {
                it.start()
                ChatState.of(it, store)
            }
    }
    val stop by lazy { StopSwitch(client, store) }
    val web = BrowserTabs(store)
    shell(
        background = "--background" in args,
        place = place,
        ops = { if (setUp) client else null },
        stops = { if (setUp) stop else null },
        web = web,
    ) { shown, hide, talk ->
        // The sign-in or the app. Linked already (device.json): the app opens at once and ui-token confirms behind it;
        // a refusal then turns
        // it into the sign-in. Otherwise nothing shows until ui-token answers (quick: it fails before any network).
        var ready by remember {
            mutableStateOf(early ?: if (install.python.isFile && File(clarkDir(), "device.json").isFile) true else null)
        }
        // "Later" at an earlier start: read before a sign-in now, whose own "Later" waits for the next start.
        var addressLeft by remember { mutableStateOf(addressPending().isFile) }
        LaunchedEffect(Unit) {
            setUp = ready == true
            if (early == null) ready = withContext(Dispatchers.IO) { tokens.isSetUp(install) }.also { setUp = it }
        }
        // The installer sets this computer up: only the sign-in is left, in its own small window (none until that is
        // known).
        if (ready == false) {
            SignInWindow(install, shown, hide) {
                setUp = true
                ready = true
            }
            return@shell
        }
        if (ready == null) return@shell
        if (addressLeft) {
            val end = { addressLeft = false }
            SignInWindow(install, shown, hide = end, resume = true, done = end)
        }
        // Centred 1200 x 760, then maximized natively once shown: restore comes back to it.
        val state = rememberWindowState(position = WindowPosition(Alignment.Center), size = DpSize(1200.dp, 760.dp))
        Window(
            onCloseRequest = hide,
            visible = shown,
            title = "Clark",
            icon = WindowIcon,
            state = state,
            undecorated = true,
        ) {
            val signals = remember { WindowSignals(window) }
            // Waking (sleep, unlock, a display change) reads every view anew: the socket may be stale.
            LaunchedEffect(signals) { signals.wakes.collect { client.reload() } }
            val frame = remember {
                window.minimumSize = Dimension(640, 520)
                WindowFrame(window, signals::wake).also { it.attach() }
            }
            val chrome = remember { Chrome(state, frame, hide) }
            DisposableEffect(window) {
                mainWindow = window
                onDispose { mainWindow = null }
            }
            // Out of view (behind other windows, or the computer locked) it is as if minimized: what moves by itself
            // stands
            // still. Compose tells only a minimized window; drawing the aurora unseen cost a third of a core.
            val unseen = rememberCovered(window, signals.open) || frame.locked.value
            CompositionLocalProvider(
                LocalLifecycleOwner provides
                    rememberLifecycleOwner(if (unseen) Lifecycle.State.CREATED else Lifecycle.State.RESUMED)
            ) {
                SafeClipboard {
                    App(
                        client,
                        wide = true,
                        chrome = chrome,
                        hereTalk = talk,
                        onScreen = signals.onScreen,
                        store = store,
                        stop = stop,
                        open = signals.open,
                        web = web,
                    )
                }
            }
        }
    }
}
