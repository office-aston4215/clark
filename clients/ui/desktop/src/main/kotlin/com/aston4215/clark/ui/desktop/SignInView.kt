package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredHeight
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.window.WindowDraggableArea
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.RectangleShape
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.key.key
import androidx.compose.ui.input.key.onPreviewKeyEvent
import androidx.compose.ui.input.key.type
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.WindowPosition
import androidx.compose.ui.window.rememberWindowState
import com.aston4215.clark.ui.AuroraStrip
import com.aston4215.clark.ui.Btn
import com.aston4215.clark.ui.BtnSize
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.CodeCells
import com.aston4215.clark.ui.ErrorBox
import com.aston4215.clark.ui.Field
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.Input
import com.aston4215.clark.ui.Kind
import com.aston4215.clark.ui.Logo
import com.aston4215.clark.ui.PAIR_LEAD
import com.aston4215.clark.ui.PAIR_TITLE
import com.aston4215.clark.ui.PairFields
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.Space
import com.aston4215.clark.ui.Spinner
import com.aston4215.clark.ui.T
import com.aston4215.clark.ui.rememberAurora
import kotlinx.coroutines.launch

private const val W = 420
private const val H = 680

/**
 * The app's first start after the installer set this computer up: a sign-in window of its own, one column (the mark,
 * email, password, authenticator code), then this Main PC's address; [done] once Clark is started. [resume]: signed in
 * already, only the address is missing. It is then asked for unseen; the window comes only with a question.
 */
@Composable
fun SignInWindow(
    install: Installation,
    shown: Boolean,
    hide: () -> Unit,
    resume: Boolean = false,
    done: () -> Unit,
) {
    val scope = rememberCoroutineScope()
    val d = remember { SetupDriver(install, SetupState(part = Part.App), scope) }
    var asked by remember { mutableStateOf(!resume) }
    LaunchedEffect(Unit) { if (resume) d.resume() else d.prepare() }
    LaunchedEffect(d.s.step) { if (d.s.step == Step.Done && (!asked || d.s.host == null)) done() }
    LaunchedEffect(d.s.failed) {
        if (!d.s.failed) return@LaunchedEffect
        d.s.totp = "" // a refused code is spent: the next one goes in
        if (d.s.otherMainPc) asked = true else if (!asked) done() // the next start tries again
    }
    val state = rememberWindowState(size = DpSize(W.dp, H.dp), position = WindowPosition(Alignment.Center))
    Window(
        onCloseRequest = hide,
        visible = shown && asked,
        title = "Clark",
        icon = WindowIcon,
        state = state,
        undecorated = true,
        transparent = true,
        resizable = false,
    ) {
        ClarkTheme {
            Box {
                when {
                    !d.s.checked -> SignInFrame(null, "", hide) {} // which of the two is known in a moment
                    d.s.step == Step.Connect -> ConnectView(d.s, d.actions.next, hide)
                    d.s.step == Step.Address || d.s.step == Step.Done -> AddressView(d.s, d.actions, hide, done)
                    else -> SignInView(d.s, d.actions.next, hide)
                }
                WindowDraggableArea(Modifier.fillMaxWidth().height(32.dp).padding(end = 46.dp)) {
                    Box(Modifier.fillMaxSize())
                }
            }
        }
    }
}

private val shape = RoundedCornerShape(Radius.lg)

/** The window both steps are drawn in: the aurora, Close, and one column of the mark, [title] and [sub]. */
@Composable
private fun SignInFrame(
    title: String?,
    sub: String,
    close: () -> Unit,
    submit: () -> Unit = {},
    content: @Composable ColumnScope.() -> Unit,
) {
    Box(Modifier.size(W.dp, H.dp).clip(shape).background(C.black).border(1.dp, C.lineSolid, shape)) {
        rememberAurora()?.let {
            Box(Modifier.fillMaxWidth().requiredHeight(575.dp).offset(y = (-200).dp)) {
                AuroraStrip(it, { 0f }, Modifier.alpha(0.55f), still = true)
            }
        }
        Box(
            Modifier.fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        0f to Color.Black.copy(alpha = 0.1f),
                        0.28f to Color.Black.copy(alpha = 0.8f),
                        0.42f to Color.Black,
                        1f to Color.Black,
                    )
                )
        )
        IconBtn(
            I.closeWindow,
            "Close",
            close,
            Modifier.align(Alignment.TopEnd).width(46.dp).height(32.dp),
            size = 32.dp,
            iconSize = 10.dp,
            shape = RectangleShape,
            color = C.fg3,
        )
        // Enter in any field (the code cells too) goes on once every answer is there.
        Column(
            Modifier.fillMaxSize()
                .onPreviewKeyEvent { e ->
                    if (e.type == KeyEventType.KeyDown && (e.key == Key.Enter || e.key == Key.NumPadEnter)) {
                        submit()
                        true
                    } else false
                }
                .padding(start = 36.dp, end = 36.dp, top = 64.dp, bottom = Space.s28),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            if (title == null) return@Column
            Box(
                Modifier.size(72.dp)
                    .clip(RoundedCornerShape(Radius.card))
                    .background(C.black)
                    .border(1.dp, C.lineSolid, RoundedCornerShape(Radius.card)),
                contentAlignment = Alignment.Center,
            ) {
                Logo(width = 30.dp, height = 45.dp)
            }
            Text(
                title,
                style = T.display1,
                color = C.fg,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = Space.s20),
            )
            Text(
                sub,
                style = T.bodySm,
                color = C.fg3,
                textAlign = TextAlign.Center,
                modifier = Modifier.padding(top = Space.s6),
            )
            content()
        }
    }
}

/** Before the sign-in of a device-only computer (board E-99): where the Main PC is, by its pairing code. */
@Composable
fun ConnectView(s: SetupState, next: () -> Unit = {}, close: () -> Unit = {}) {
    val scope = rememberCoroutineScope()
    fun go(host: String?) {
        if (host == null) return
        s.url = "wss://$host/devices"
        next()
    }
    val find = { scope.launch { go(s.pair.find()) }.let {} }
    SignInFrame(PAIR_TITLE, PAIR_LEAD, close, find) {
        Column(Modifier.fillMaxWidth().weight(1f).padding(top = Space.s28)) {
            PairFields(s.pair, find, { go(s.pair.typed()) }, ::go)
        }
        Btn(
            if (s.pair.busy) "Connecting…" else "Continue",
            find,
            Modifier.fillMaxWidth(),
            kind = Kind.Primary,
            enabled = s.pair.code.length == 6 && !s.pair.busy,
            size = BtnSize.Main,
        )
    }
}

/**
 * One column: the mark, "Sign in to Clark", the account and one authenticator code. One sign-in: the app shares this
 * computer's device session (`clark.device ui-token`).
 */
@Composable
fun SignInView(s: SetupState, signIn: () -> Unit = {}, close: () -> Unit = {}) {
    val submit = { if (s.signInOk() && !s.busy) signIn() }
    SignInFrame("Sign in to Clark", "Use your Clark account.", close, submit) {
        Column(
            Modifier.fillMaxWidth().padding(top = Space.s28),
            verticalArrangement = Arrangement.spacedBy(Space.s18),
        ) {
            if (s.role == "device")
                Input(
                    s.url,
                    { s.url = it },
                    Modifier.fillMaxWidth(),
                    label = "Main PC's address",
                    mono = true,
                    enabled = !s.busy,
                )
            Input(
                s.email,
                { s.email = it },
                Modifier.fillMaxWidth(),
                label = "Email",
                placeholder = "you@example.com",
                enabled = !s.busy,
                field = Field.Email,
                last = false,
            )
            Input(
                s.password,
                { s.password = it },
                Modifier.fillMaxWidth(),
                label = "Password",
                secret = true,
                enabled = !s.busy,
                last = false,
            )
            Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
                Text("Authenticator code", style = T.meta, color = C.fg3)
                CodeCells(s.totp, { s.totp = it }, error = s.wrongCode && s.totp.isEmpty())
                Text(
                    "The 6-digit code from your authenticator app.",
                    style = T.meta,
                    color = C.fg4,
                )
            }
            s.problem?.let { ErrorBox(it.lines().first().removePrefix("Failed: ")) }
        }
        Spacer(Modifier.weight(1f))
        Box(Modifier.fillMaxWidth()) {
            Btn(
                if (s.busy) "Signing in…" else "Sign in",
                submit,
                Modifier.fillMaxWidth(),
                kind = Kind.Primary,
                enabled = s.signInOk() && !s.busy,
                size = BtnSize.Main,
            )
        }
    }
}

/** After the sign-in of a Main PC: its address on the way, refused or in use by another PC, then what it is. */
@Composable
fun AddressView(s: SetupState, on: SetupActions = SetupActions(), close: () -> Unit = {}, open: () -> Unit = {}) {
    val host = s.host
    val (title, sub) =
        when {
            s.failed && host != null -> "Clark did not start" to "Remote access is set up."
            s.failed && s.otherMainPc ->
                "This account already has a Main\u00a0PC" to
                    "Moving here disconnects the other computer from your phone and other devices. Its data stays there."
            s.failed ->
                "Remote access is not set up" to
                    "Clark works on this PC. Until this is done, your phone and other devices cannot reach it."
            s.step == Step.Done && host != null ->
                "Clark is ready" to "Your phone and other devices reach this PC through its own address."
            else -> "Setting up remote access" to "For your phone and other devices."
        }
    SignInFrame(title, sub, close) {
        Column(
            Modifier.fillMaxWidth().weight(1f).padding(top = Space.s28),
            verticalArrangement = Arrangement.spacedBy(Space.s18),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            when {
                s.failed -> if (!s.otherMainPc) ErrorBox(s.problem.orEmpty().lines().first().removePrefix("Failed: "))
                s.step == Step.Done && host != null -> {
                    CopyRow("Remote access", host, on.copy)
                    CopyRow("Google redirect URI", "https://$host/ui/google/callback", on.copy)
                    Text(
                        "To connect Google, add the redirect URI to your OAuth client in the Google Cloud console.",
                        Modifier.fillMaxWidth(),
                        style = T.meta,
                        color = C.fg4,
                    )
                }
                else -> Spinner()
            }
        }
        Column(verticalArrangement = Arrangement.spacedBy(Space.s10)) {
            @Composable
            fun Wide(text: String, kind: Kind, action: () -> Unit) =
                Btn(text, action, Modifier.fillMaxWidth(), kind = kind, size = BtnSize.Main)
            when {
                s.failed && host != null -> Wide("Try again", Kind.Primary, on.runAgain)
                s.failed && s.otherMainPc -> {
                    Wide("Move to this PC", Kind.Primary, on.move)
                    Wide("Cancel", Kind.Pill, on.later)
                }
                s.failed -> {
                    Wide("Try again", Kind.Primary, on.runAgain)
                    Wide("Later", Kind.Pill, on.later)
                }
                s.step == Step.Done -> Wide("Open Clark", Kind.Primary, open)
            }
        }
    }
}

/** A value to take elsewhere, under its [label]. */
@Composable
private fun CopyRow(label: String, value: String, copy: (String) -> Unit) =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        Text(label, style = T.meta, color = C.fg3)
        Row(
            Modifier.fillMaxWidth()
                .clip(RoundedCornerShape(Radius.xl))
                .background(C.field)
                .border(1.dp, C.tint3, RoundedCornerShape(Radius.xl))
                .padding(start = Space.s12, end = Space.s6, top = Space.s6, bottom = Space.s6),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Text(value, Modifier.weight(1f), style = T.monoSm, color = C.fg)
            Btn("Copy", { copy(value) }, icon = I.copy, size = BtnSize.Row)
        }
    }
