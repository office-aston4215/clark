package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.requiredHeight
import androidx.compose.foundation.layout.safeDrawing
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch

// The phone's first run and its Sign-in and permissions page (boards SetupPhone, PermsPhone). Stateless: the Android
// activities run the sign-in and read the grants, and pass them in.

/** A permission as the boards list it: what it is, why Clark needs it, and whether it is allowed now. */
class PhonePerm(val title: String, val why: String, val allowed: Boolean, val allowedText: String = "Allowed")

/** The sign-in form's fields, owned by the activity so a rotation keeps them. */
class PhoneSignIn {
    var email by mutableStateOf("")
    var password by mutableStateOf("")
    var code by mutableStateOf("")
    var busy by mutableStateOf(false)
    var problem by mutableStateOf<String?>(null)
    /** The code was refused, not something else. */
    var wrongCode by mutableStateOf(false)
}

private val lead
    @Composable get() = T.body.copy(lineHeight = 22.4.sp)

private fun PhoneSignIn.ready(code: String = this.code) =
    email.isNotBlank() && password.isNotBlank() && code.length == 6 && !busy

/** The 48-high full-width button of the phone boards: the primary button, as the Windows sign-in window's. */
@Composable
private fun BigBtn(text: String, onClick: () -> Unit) =
    Btn(text, onClick, Modifier.fillMaxWidth(), kind = Kind.Primary, size = BtnSize.Main)

/**
 * The aurora behind a phone setup screen, held still, faded to [alpha] and raised by [lift] (the boards' translateY).
 * It is [lift] taller than the screen, so raising it leaves no bare band (a hard edge) at the bottom.
 */
@Composable
private fun StillAurora(alpha: Float, lift: Dp) {
    val model = rememberAurora() ?: return
    BoxWithConstraints(Modifier.fillMaxSize()) {
        Box(Modifier.fillMaxWidth().requiredHeight(maxHeight + lift).offset(y = -lift / 2)) {
            AuroraStrip(model, { 0f }, Modifier.alpha(alpha), still = true)
        }
    }
}

/**
 * Board SetupPhone: sign in, allow restricted settings, the permissions, you are set ([step] 0..3), under the four
 * progress bars. The board's Google button is the owner's email, password and authenticator code here (the sign-in the
 * app has).
 */
@Composable
@OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)
fun PhoneSetup(
    step: Int,
    form: PhoneSignIn,
    perms: List<PhonePerm>,
    device: String,
    mainPc: String,
    onSignIn: () -> Unit,
    onAppInfo: () -> Unit,
    onBack: () -> Unit,
    onPerm: (Int) -> Unit,
    onContinue: () -> Unit,
    onOpen: () -> Unit,
    onPrev: () -> Unit = onBack,
    /** "Connect to the Main PC", shown in the first step's place until it is found; null: it is known. */
    pair: PairForm? = null,
    /** The host found or typed; null: back from the sign-in to look for it again. */
    onPair: (String?) -> Unit = {},
) {
    // The system back goes a step back (Restricted to Sign in, Permissions to Restricted), not out of the app.
    val connecting = step == 0 && pair != null
    BackHandler(enabled = step in 0..2 && !connecting) {
        when (step) {
            0 -> if (!form.busy) onPair(null)
            1 -> onBack()
            else -> onPrev()
        }
    }
    PhoneWindow {
        StillAurora(0.5f, 60.dp)
        Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing).drawBehind { scrim() }) {
            Row(
                Modifier.padding(start = Space.s24, end = Space.s24, top = Space.s6, bottom = Space.s14),
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                repeat(4) { i ->
                    Box(
                        Modifier.weight(1f)
                            .height(4.dp)
                            .clip(RoundedCornerShape(Radius.xs))
                            .background(fade(if (i <= step) C.fg else C.lineStrong, Motion.PANEL))
                    )
                }
            }
            // A step slides in from the side it comes from: forward from the right, back from the left.
            AnimatedContent(
                if (connecting) -1 else step,
                Modifier.weight(1f).fillMaxWidth(),
                transitionSpec = {
                    val way = if (targetState > initialState) 1 else -1
                    (slideInHorizontally(Motion.spec(Motion.PANEL)) { way * it / 5 } +
                        fadeIn(Motion.spec(Motion.PANEL))) togetherWith
                        (slideOutHorizontally(Motion.spec(Motion.PANEL)) { -way * it / 5 } +
                            fadeOut(Motion.spec(Motion.SCRIM)))
                },
            ) { shown ->
                Column(Modifier.fillMaxSize()) {
                    when (shown) {
                        -1 -> pair?.let { ConnectStep(it, onPair) }
                        0 -> SignInStep(form, mainPc, onSignIn)
                        1 -> RestrictedStep(onAppInfo, onBack)
                        2 -> PermsStep(perms, onPerm, onContinue, onPrev)
                        else -> SetStep(device, perms, onPerm, onOpen)
                    }
                }
            }
        }
    }
}

/**
 * The black window of a page outside the shell: it says itself that this is the phone ([isPhone]), so the kit has its
 * sizes.
 */
@Composable
private fun PhoneWindow(content: @Composable BoxScope.() -> Unit) =
    CompositionLocalProvider(LocalMenuButton provides {}) {
        Box(Modifier.fillMaxSize().background(C.black), content = content)
    }

/** The boards' dark ellipse behind the words (radial 60% x 34%, .92 -> .6 -> 0), from 40 above the box. */
private fun androidx.compose.ui.graphics.drawscope.DrawScope.scrim() {
    val top = -40.dp.toPx()
    val h = size.height - top
    val c = Offset(size.width / 2, top + h / 2)
    val rx = 0.6f * size.width
    val ry = 0.34f * h
    scale(1f, ry / rx, pivot = c) {
        drawCircle(
            Brush.radialGradient(
                0f to Color.Black.copy(alpha = 0.92f),
                0.6f to Color.Black.copy(alpha = 0.6f),
                1f to Color.Transparent,
                center = c,
                radius = rx,
            ),
            radius = rx,
            center = c,
        )
    }
}

/**
 * The sign-in as the Windows sign-in window draws it (SignInView), over the phone's height: the mark and words centred
 * in the upper half, the account, the six code cells and the button in the lower half.
 */
@Composable
private fun ColumnScope.SignInStep(form: PhoneSignIn, mainPc: String, onSignIn: () -> Unit) {
    BoxWithConstraints(Modifier.weight(1f).fillMaxWidth()) {
        Column(
            Modifier.fillMaxWidth()
                .verticalScroll(rememberScrollState())
                .heightIn(min = maxHeight)
                .padding(start = Space.s24, end = Space.s24, bottom = Space.s24),
            horizontalAlignment = Alignment.CenterHorizontally,
        ) {
            Column(
                Modifier.fillMaxWidth().weight(1f).heightIn(min = 220.dp),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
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
                    "Sign in to Clark",
                    style = T.display1,
                    color = C.fg,
                    modifier = Modifier.padding(top = Space.s20),
                )
                Text(
                    "Use your Clark account.",
                    style = T.bodySm,
                    color = C.fg3,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.padding(top = Space.s6),
                )
            }
            Column(Modifier.fillMaxWidth().weight(1f), verticalArrangement = Arrangement.spacedBy(Space.s14)) {
                SignInFields(form, onSignIn)
                Spacer(Modifier.weight(1f).heightIn(min = Space.s10))
                Btn(
                    if (form.busy) "Signing in\u2026" else "Sign in",
                    onSignIn,
                    Modifier.fillMaxWidth(),
                    kind = Kind.Primary,
                    enabled = form.ready(),
                    size = BtnSize.Main,
                )
                Text(
                    "Main PC: $mainPc",
                    style = T.meta,
                    color = C.fg4,
                    textAlign = TextAlign.Center,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
    }
}

/** The account, the authenticator code and what was refused: for this phone, and for the watch it adds. */
@Composable
private fun SignInFields(form: PhoneSignIn, onSubmit: () -> Unit) {
    Input(
        form.email,
        { form.email = it },
        Modifier.fillMaxWidth(),
        label = "Email",
        placeholder = "you@example.com",
        enabled = !form.busy,
        field = Field.Email,
        last = false,
    )
    Input(
        form.password,
        { form.password = it },
        Modifier.fillMaxWidth(),
        label = "Password",
        secret = true,
        enabled = !form.busy,
        last = false,
    )
    Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
        Text("Authenticator code", style = T.meta, color = C.fg3)
        // the sixth digit signs in, as the authenticator code fields of other apps do
        CodeCells(
            form.code,
            { code ->
                val done = code.length == 6 && code != form.code
                form.code = code
                if (done && form.ready(code)) onSubmit()
            },
            error = form.wrongCode && form.code.isEmpty(),
        )
        Text("The 6-digit code from your authenticator app.", style = T.meta, color = C.fg4)
    }
    AnimatedVisibility(
        form.problem != null,
        enter = fadeIn(Motion.spec(Motion.SCRIM)) + expandVertically(Motion.spec(Motion.SCRIM)),
        exit = fadeOut(Motion.spec(Motion.HOVER)) + shrinkVertically(Motion.spec(Motion.SCRIM)),
    ) {
        form.problem?.let { ErrorBox(it) }
    }
}

/** A step's heading: title 22 and its lead line. */
@Composable
private fun Heading(title: String, text: String) {
    Text(title, style = T.title2, color = C.fg)
    Text(text, style = lead, color = C.fg3, modifier = Modifier.padding(top = Space.s8))
}

@Composable
private fun Numbered(n: Int, text: AnnotatedString, first: Boolean) {
    Row(
        Modifier.fillMaxWidth().hairline(!first).heightIn(min = 58.dp).padding(vertical = Space.s8),
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(Modifier.size(24.dp).border(1.5.dp, C.fg5, CircleShape), contentAlignment = Alignment.Center) {
            Text("$n", style = T.meta, color = C.fg3)
        }
        Text(text, style = T.body, color = C.fg)
    }
}

private fun bold(before: String, b: String, after: String = "") = buildAnnotatedString {
    append(before)
    withStyle(SpanStyle(fontWeight = FontWeight.SemiBold)) { append(b) }
    append(after)
}

/**
 * A setup step with words: the heading, its card 20 under it, and at the bottom the button with the way back under it.
 * Every such step has the same places.
 */
@Composable
private fun ColumnScope.WordsStep(
    title: String,
    text: String,
    button: String,
    onButton: () -> Unit,
    onBack: (() -> Unit)?,
    enabled: Boolean = true,
    scroll: Boolean = true,
    body: @Composable ColumnScope.() -> Unit,
) {
    Column(
        Modifier.weight(1f)
            .fillMaxWidth()
            .then(if (scroll) Modifier.verticalScroll(rememberScrollState()) else Modifier)
            .padding(start = Space.s24, end = Space.s24, top = Space.s8, bottom = Space.s14)
    ) {
        Heading(title, text)
        Spacer(Modifier.height(Space.s20))
        body()
    }
    Column(Modifier.padding(start = Space.s24, end = Space.s24, bottom = Space.s24), Arrangement.spacedBy(Space.s10)) {
        Btn(button, onButton, Modifier.fillMaxWidth(), kind = Kind.Primary, enabled = enabled, size = BtnSize.Main)
        // its place is kept where there is no way back: the button stands at one height in every step
        Box(
            Modifier.fillMaxWidth()
                .height(40.dp)
                .then(
                    if (onBack == null) Modifier
                    else Modifier.clickable(remember { MutableInteractionSource() }, null, onClick = onBack)
                ),
            contentAlignment = Alignment.Center,
        ) {
            if (onBack != null) Text("Back", style = T.body, color = C.fg3)
        }
    }
}

/** Board E-120: where the Main PC is, by its pairing code; the QR code's link fills it in. */
@Composable
private fun ColumnScope.ConnectStep(pair: PairForm, onPair: (String?) -> Unit) {
    val scope = rememberCoroutineScope()
    fun find() {
        scope.launch { pair.find()?.let(onPair) }
    }
    WordsStep(
        PAIR_TITLE,
        "$PAIR_LEAD Scan the QR code with the camera app, or enter the pairing code here.",
        if (pair.busy) "Connecting\u2026" else "Continue",
        ::find,
        onBack = null,
        enabled = pair.code.length == 6 && !pair.busy,
    ) {
        PairFields(pair, ::find, { pair.typed()?.let(onPair) }, onPair)
        Text(
            "Main PC: ${pair.host}",
            style = T.meta,
            color = C.fg4,
            modifier = Modifier.padding(top = Space.s16, bottom = Space.s8),
        )
    }
}

@Composable
private fun ColumnScope.RestrictedStep(onAppInfo: () -> Unit, onBack: () -> Unit) =
    WordsStep(
        "Allow restricted settings",
        "Android blocks two permissions for apps installed from a file. Unblock them once, then come back.",
        "Open App info",
        onAppInfo,
        onBack,
    ) {
        Glass(Modifier.fillMaxWidth(), PaddingValues(horizontal = Space.s16, vertical = Space.s4)) {
            Numbered(1, bold("Open ", "App info", " for Clark"), first = true)
            Numbered(2, bold("Tap ", "⋮", " at the top right"), first = false)
            Numbered(3, bold("Tap ", "Allow restricted settings", " and confirm"), first = false)
        }
    }

/** One permission: the green or amber dot, what and why, then "Allowed" or the Allow button. */
@Composable
fun PermRow(p: PhonePerm, first: Boolean = false, onClick: () -> Unit) {
    Row(
        Modifier.fillMaxWidth().hairline(!first).pressRow(onClick).heightIn(min = 58.dp).padding(vertical = Space.s8),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Dot(fade(if (p.allowed) C.ok else C.warn, Motion.SCRIM), halo = true)
        Column(Modifier.weight(1f)) {
            Text(p.title, style = T.body, color = C.fg)
            Text(p.why, style = T.bodySm.copy(lineHeight = 18.2.sp), color = C.fg4)
        }
        // a grant made in Settings turns the button into its word as the page comes back; the row takes the tap
        AnimatedContent(
            p.allowed,
            transitionSpec = { fadeIn(Motion.spec(Motion.SCRIM)) togetherWith fadeOut(Motion.spec(Motion.HOVER)) },
            contentAlignment = Alignment.CenterEnd,
        ) { allowed ->
            if (allowed) Text(p.allowedText, style = T.bodySm, color = C.fg3)
            else
                Box(
                    Modifier.height(40.dp).clip(CircleShape).background(C.fg).padding(horizontal = Space.s14),
                    contentAlignment = Alignment.Center,
                ) {
                    Text("Allow", style = rowText().copy(fontWeight = FontWeight.Medium), color = C.black)
                }
        }
    }
}

@Composable
private fun ColumnScope.PermsStep(
    perms: List<PhonePerm>,
    onPerm: (Int) -> Unit,
    onContinue: () -> Unit,
    onBack: () -> Unit,
) =
    WordsStep(
        "Permissions",
        "Each one, and why Clark needs it. You can change them later in Settings.",
        "Continue",
        onContinue,
        onBack,
        scroll = false, // the card scrolls, under a heading that stays
    ) {
        Glass(
            Modifier.fillMaxWidth().weight(1f, fill = false),
            PaddingValues(horizontal = Space.s16, vertical = Space.s4),
        ) {
            Column(Modifier.verticalScroll(rememberScrollState())) {
                perms.forEachIndexed { i, p -> PermRow(p, first = i == 0) { onPerm(i) } }
            }
        }
    }

/** The last step's title and line; the missing permissions are listed under them. */
fun setWords(device: String, perms: List<PhonePerm>): Pair<String, String> {
    val missing = perms.filter { !it.allowed }.map { it.title }
    val tile = "Add the \"Clark stop\" tile to your quick panel."
    return if (missing.isEmpty()) "You are set" to "$device is signed in and Clark has every permission. $tile"
    else
        "Signed in, ${plural(missing.size, "permission")} missing" to
            "You can also allow them later in Sign-in and permissions. $tile"
}

@Composable
private fun ColumnScope.SetStep(device: String, perms: List<PhonePerm>, onPerm: (Int) -> Unit, onOpen: () -> Unit) {
    val (title, text) = setWords(device, perms)
    val missing = perms.withIndex().filter { !it.value.allowed }
    val color = if (missing.isEmpty()) C.ok else C.warn
    Column(
        Modifier.weight(1f).fillMaxWidth().verticalScroll(rememberScrollState()).padding(horizontal = Space.s28),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.Center,
    ) {
        Box(Modifier.size(60.dp).border(1.5.dp, color, CircleShape), contentAlignment = Alignment.Center) {
            Icon(I.check, 26.dp, color)
        }
        Text(title, style = T.title2, color = C.fg, modifier = Modifier.padding(top = Space.s20))
        Text(
            text,
            style = lead,
            color = C.fg3,
            textAlign = TextAlign.Center,
            modifier = Modifier.padding(top = Space.s8),
        )
        if (missing.isNotEmpty())
            Glass(
                Modifier.padding(top = Space.s14).fillMaxWidth(),
                PaddingValues(start = Space.s16, end = Space.s16, top = Space.s4, bottom = Space.s14),
            ) {
                missing.forEach { (i, p) -> PermRow(p) { onPerm(i) } }
            }
    }
    Column(Modifier.padding(start = Space.s24, end = Space.s24, bottom = Space.s24)) { BigBtn("Open Clark", onOpen) }
}

/**
 * Board PermsPhone: the account, the permissions with how many are allowed, and where restricted settings are.
 * [onRestricted] null: they do not apply here, no line. [extra] is what the page holds beyond the board (the phone
 * unlock).
 */
@Composable
fun PermsPage(
    signedIn: Boolean,
    perms: List<PhonePerm>,
    onBack: () -> Unit,
    onSignIn: () -> Unit,
    onPerm: (Int) -> Unit,
    onRestricted: (() -> Unit)?,
    extra: @Composable ColumnScope.() -> Unit = {},
) {
    PhoneWindow {
        StillAurora(0.25f, 120.dp)
        Column(Modifier.fillMaxSize().windowInsetsPadding(WindowInsets.safeDrawing)) {
            Row(
                Modifier.height(56.dp).padding(start = Space.s6, end = Space.s10),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s6),
            ) {
                IconBtn(I.back, "Back", onBack, size = 44.dp, iconSize = 18.dp, color = C.fg3)
                Text("Sign-in and permissions", style = T.title3, color = C.fg)
            }
            Column(
                Modifier.weight(1f)
                    .verticalScroll(rememberScrollState())
                    .padding(start = Space.s16, end = Space.s16, top = Space.s4, bottom = Space.s16),
                verticalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                Glass(Modifier.fillMaxWidth(), PaddingValues(horizontal = Space.s16, vertical = Space.s14)) {
                    HeadRow(I.lock, if (signedIn) "Signed in" else "Signed out", "Owner") {
                        Btn(if (signedIn) "Sign in again" else "Sign in", onSignIn)
                    }
                }
                Section(
                    "Permissions",
                    Modifier.fillMaxWidth(),
                    meta = "${perms.count { it.allowed }} of ${perms.size}",
                ) {
                    perms.forEachIndexed { i, p -> PermRow(p) { onPerm(i) } }
                }
                if (onRestricted != null)
                    Text(
                        "Accessibility needs \"Allow restricted settings\" first: App info › ⋮ › Allow restricted settings.",
                        style = T.bodySm,
                        color = C.fg4,
                        modifier =
                            Modifier.padding(horizontal = Space.s4)
                                .clickable(remember { MutableInteractionSource() }, null, onClick = onRestricted),
                    )
                extra()
            }
        }
    }
}

/** A card's first row: its icon in a circle, what it is, and [rest] at the right. */
@Composable
private fun HeadRow(glyph: Glyph, title: String, sub: String, rest: @Composable () -> Unit = {}) =
    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
        Box(Modifier.size(40.dp).clip(CircleShape).background(C.surface3), contentAlignment = Alignment.Center) {
            Icon(glyph, 18.dp, C.fg3)
        }
        Column(Modifier.weight(1f)) {
            Text(title, style = T.body, color = C.fg)
            Text(sub, style = T.bodySm, color = C.fg4)
        }
        rest()
    }

/**
 * "Add watch", for the `extra` of [PermsPage]. [watch]: the name of the watch near this phone that has Clark, null:
 * none. [added]: the name of the one just added, whose row then stands alone. The sign-in in [form] is the watch's own.
 */
@Composable
fun AddWatchSection(watch: String?, form: PhoneSignIn, added: String? = null, onAdd: () -> Unit) =
    Section("Watch", Modifier.fillMaxWidth()) {
        Column(Modifier.padding(top = Space.s6), verticalArrangement = Arrangement.spacedBy(Space.s14)) {
            when {
                added != null -> HeadRow(I.watch, added, "Signed in to Clark") { Icon(I.check, 18.dp, C.ok) }
                watch == null && !form.busy -> {
                    HeadRow(I.watch, "No watch found", "Install Clark on the watch and keep it near this phone")
                    form.problem?.let { ErrorBox(it) } // it went out of reach during the add
                }
                else -> {
                    HeadRow(
                        I.watch,
                        watch ?: "Watch out of reach",
                        if (watch != null) "Connected to this phone" else "Keep it near this phone",
                    )
                    Text(
                        "The watch gets a session of its own, which ends when you remove it in Devices. Sign in for it here. It " +
                            "then talks to Clark, shows reports and calls, and sends the health data you allow on the watch.",
                        style = T.bodySm,
                        color = C.fg3,
                    )
                    SignInFields(form, onAdd)
                    Btn(
                        if (form.busy) "Adding\u2026" else "Add watch",
                        onAdd,
                        Modifier.fillMaxWidth(),
                        kind = Kind.Primary,
                        enabled = form.ready(),
                        size = BtnSize.Main,
                    )
                }
            }
        }
    }
