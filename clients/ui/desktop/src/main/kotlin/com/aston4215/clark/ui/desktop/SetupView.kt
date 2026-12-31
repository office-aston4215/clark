package com.aston4215.clark.ui.desktop

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.Crossfade
import androidx.compose.animation.core.animateDpAsState
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import com.aston4215.clark.ui.API_HOST
import com.aston4215.clark.ui.Btn
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.Icon
import com.aston4215.clark.ui.Input
import com.aston4215.clark.ui.Kind
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.PairForm
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.Space
import com.aston4215.clark.ui.Spinner
import com.aston4215.clark.ui.T
import com.aston4215.clark.ui.Tag
import com.aston4215.clark.ui.fade
import com.aston4215.clark.ui.hairline
import com.aston4215.clark.ui.jsonObject
import com.aston4215.clark.ui.str
import java.io.File
import java.net.URI
import kotlinx.serialization.json.JsonObject

/** The setup steps of board SetupWin, in its order; a role shows the ones it has ([SetupState.steps]). */
enum class Step {
    Role,
    Database,
    Secrets,
    Install,
    Connect,
    SignIn,
    Address,
    Done,
}

/** One line of the install list: a step and how long it took (ms), or the one running, or the one that failed. */
class Work(label: String, val fromJson: Boolean = false, var start: Long = System.currentTimeMillis()) {
    /** The installer's rows say what was done once done ("Pause Clark: task disabled, 9 processes stopped"). */
    var label by mutableStateOf(label)
    var ms by mutableStateOf<Long?>(null)
    var failed by mutableStateOf(false)
    var progress by mutableStateOf<String?>(null)
}

/**
 * What the setup steps show: the answers typed, the step, and the install's progress. [SetupDriver] runs the steps and
 * fills it; [SetupCard] and [SignInView] only draw it, so a test can draw each step.
 */
class SetupState(val part: Part = Part.Installer) {
    /** The checkout to take over, found by [SetupDriver.prepare]. */
    var checkout by mutableStateOf<String?>(null)
    /** main or device. */
    var choice by mutableStateOf("main")
    var step by mutableStateOf(if (part == Part.App) Step.SignIn else Step.Role)
    var dataDir by mutableStateOf<String?>(null)
    var hosted by mutableStateOf(false)
    var authUrl by mutableStateOf(Baked.authUrl)
    var apiUrl by mutableStateOf("")
    var accessToken by mutableStateOf("")
    var dbPassword by mutableStateOf("")
    var serviceKey by mutableStateOf("")
    /** Names of the keys Credential Manager holds (an empty field keeps its key); null: not read. */
    var stored by mutableStateOf<Set<String>?>(null)
    /** The data project set up here before: its password and key may be stored. */
    var storedApi by mutableStateOf<String?>(null)
    /** config.json names the data folder already: it stays. */
    var dataFixed by mutableStateOf(false)
    /** [SetupDriver.prepare] has looked at this computer. */
    var checked by mutableStateOf(false)

    fun has(key: String) = stored?.contains(key) == true

    /** What this computer holds already, from its config.json. */
    fun fill(config: JsonObject, fresh: File) {
        storedApi = config.str("api_url")
        hosted = config.str("mode") == "hosted"
        if (hosted) apiUrl = storedApi.orEmpty()
        dataFixed = config.str("data_dir") != null
        dataDir = config.str("data_dir") ?: checkout?.let { File(it, "data").path } ?: fresh.path
    }

    var clientId by mutableStateOf("")
    var clientSecret by mutableStateOf("")

    /** The two are stored as one key: a half would be dropped. */
    fun googleProblem(): String? =
        if (clientId.isBlank() == clientSecret.isBlank()) null else "Enter both the client ID and the secret."

    /** The step before a device-only computer's sign-in, which finds [url]. */
    val pair = PairForm()
    var url by mutableStateOf("wss://$API_HOST/devices")
    var key by mutableStateOf(Baked.publishableKey)
    var email by mutableStateOf("")
    var password by mutableStateOf("")
    var totp by mutableStateOf("")
    /** The address this Main PC was given; null when it had one, or has none yet. */
    var host by mutableStateOf<String?>(null)
    val works = mutableStateListOf<Work>()
    /** The last line a step wrote, as written; the mono box shows its text ([logText]). */
    var last by mutableStateOf("")
    var stepOf by mutableStateOf<Pair<Int, Int>?>(null)
    var busy by mutableStateOf(false)
    /** How long its commands ran in all, for the installer's "Installed in". */
    var spent = 0L
    var finished by mutableStateOf(false)
    var failed by mutableStateOf(false)
    var problem by mutableStateOf<String?>(null)
    /** The authenticator code was refused, not something else (GoTrue's code). */
    val wrongCode
        get() = problem?.contains("mfa_verification_failed") == true

    /** The account's address belongs to another Main PC (clark.setup.address). */
    val otherMainPc
        get() = problem?.contains("main_pc_exists") == true

    /** The sign-in this computer had is over (clark.setup.address). */
    val signedOut
        get() = problem?.contains("signed_out") == true

    /** Every line, for Copy log (also appended to setup.log). */
    val log = mutableStateListOf<String>()

    val role: String
        get() = if (choice == "device") "device" else "main"

    /** The installer runs every step before the sign-in; the app's sign-in window, the rest. */
    fun steps(): List<Step> =
        when {
            part == Part.App ->
                if (role == "device") listOf(Step.Connect, Step.SignIn, Step.Done)
                else listOf(Step.SignIn, Step.Address, Step.Done)
            role == "device" -> listOf(Step.Role, Step.Install)
            else -> listOf(Step.Role, Step.Database, Step.Secrets, Step.Install)
        }

    /**
     * What the Database step still needs, null when `clark.setup install` accepts it (core/src/clark/setup/run.py
     * `_run`).
     */
    fun databaseProblem(): String? {
        val auth = authUrl.trim().trimEnd('/')
        if (runCatching { URI(auth).scheme }.getOrNull()?.lowercase() != "https")
            return "This Clark was built without its sign-in project."
        if (dataDir?.let { File(it.trim()).isAbsolute } == false) return "The data folder must be a full path."
        if (!hosted) return null
        val api = apiUrl.trim().trimEnd('/')
        val kept = api == storedApi
        return when {
            !runCatching { URI(api).host }.getOrNull()?.lowercase().orEmpty().endsWith(".supabase.co") ->
                "Enter the project URL: https://<ref>.supabase.co"
            api == auth -> "The data project must be different from the sign-in project."
            accessToken.isBlank() -> "Enter the Supabase access token."
            dbPassword.isBlank() && !(kept && has("db_url")) -> "Enter the database password."
            serviceKey.isBlank() && !(kept && has("service_key")) -> "Enter the service role key."
            else -> null
        }
    }

    /**
     * The sign-in answers `clark.setup signin` needs (`SignIn`): email, password and one code (the app shares the
     * session).
     */
    fun signInOk(): Boolean =
        email.isNotBlank() && password.isNotBlank() && totp.length == 6 && (role != "device" || url.isNotBlank())

    fun next() {
        steps().let { s -> step = s[(s.indexOf(step) + 1).coerceAtMost(s.lastIndex)] }
    }

    fun back() {
        steps().let { s -> step = s[(s.indexOf(step) - 1).coerceAtLeast(0)] }
    }

    /** A line of a running step: kept, shown in the mono box, and a `step` line closes the row before it. */
    fun line(raw: String) {
        log.add(raw)
        val o = jsonObject(raw)
        if (o == null || o.keys != setOf("progress")) last = raw // a percent moves the row's bar, it says nothing
        if (o == null) return
        o.str("step")?.let { label ->
            close()
            works.add(Work(label, fromJson = true))
            val i = o.str("i")?.toIntOrNull()
            val n = o.str("n")?.toIntOrNull()
            if (i != null && n != null) stepOf = i to n
        }
        o.str("progress")?.toDoubleOrNull()?.let { p -> works.lastOrNull()?.progress = "${(p * 100).toInt()}%" }
    }

    /** The running row is done. */
    fun close() {
        works
            .lastOrNull()
            ?.takeIf { it.ms == null && !it.failed }
            ?.let { it.ms = System.currentTimeMillis() - it.start }
    }
}

/** The Role step's line: what the check found on this computer. */
fun foundText(s: SetupState): String =
    when {
        !s.checked -> "Checking what is on this computer…"
        s.checkout != null -> "Clark runs here from ${s.checkout}. Choose what this computer will be."
        s.dataFixed -> "Data of an earlier Clark is in ${s.dataDir}. Choose what this computer will be."
        else -> "Clark is not set up here yet. Choose what this computer will be."
    }

class SetupActions(
    val next: () -> Unit = {},
    val back: () -> Unit = {},
    val runAgain: () -> Unit = {},
    val copy: (String) -> Unit = {},
    val move: () -> Unit = {},
    val later: () -> Unit = {},
)

internal val subStyle
    @Composable get() = T.body.copy(lineHeight = 22.4.sp)

/** A screen's title and the line under it. */
@Composable
internal fun Heading(title: String, sub: String) {
    Text(title, style = T.title2, color = C.fg)
    Text(sub, style = subStyle, color = C.fg3, modifier = Modifier.padding(top = Space.s6))
}

/** The current step's page, inside the installer's window. */
@Composable
fun SetupCard(s: SetupState, on: SetupActions) {
    // A step comes in with a fade and a short slide: from the right going on, from the left going back.
    AnimatedContent(
        s.step to (s.failed && s.step == Step.Install),
        transitionSpec = {
            val back = targetState.first < initialState.first
            (fadeIn(Motion.spec(Motion.PAGE)) +
                slideInHorizontally(Motion.spec(Motion.PANEL)) { (if (back) -it else it) / 16 }) togetherWith
                fadeOut(Motion.spec(Motion.PAGE))
        },
    ) { (step, failed) ->
        when {
            failed -> Failed(s, on)
            step == Step.Role -> RoleStep(s, on)
            step == Step.Database -> DatabaseStep(s, on)
            step == Step.Secrets -> SecretsStep(s, on)
            else -> InstallStep(s, on) // the installer's last step: the sign-in is the app's own window
        }
    }
}

/** From a screen's subtitle to its content, the same on every screen of the installer. */
private val GAP = 18.dp

/**
 * Title, subtitle, the body and the footer row at the bottom of the card. A tall body scrolls; one with a [WorkList]
 * does not ([scroll] false): there only the rows do.
 */
@Composable
internal fun Page(
    title: String,
    sub: String,
    footer: @Composable RowScope.() -> Unit,
    scroll: Boolean = true,
    body: @Composable ColumnScope.() -> Unit,
) {
    Column(Modifier.fillMaxSize()) {
        Heading(title, sub)
        Column(
            Modifier.padding(top = GAP)
                .weight(1f)
                .fillMaxWidth()
                .then(if (scroll) Modifier.verticalScroll(rememberScrollState()) else Modifier),
            content = body,
        )
        FooterRow(Modifier.padding(top = Space.s16), footer)
    }
}

/** The buttons' row: one height, so they stand at one place on every screen. */
@Composable
internal fun FooterRow(modifier: Modifier = Modifier, content: @Composable RowScope.() -> Unit) =
    Row(
        modifier.fillMaxWidth().height(32.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
        content = content,
    )

/** A setup step's footer: the step marks and a quiet line at the left, Back (when given) and Continue at the right. */
@Composable
private fun RowScope.Footer(
    s: SetupState,
    on: SetupActions,
    back: Boolean = true,
    meta: String = "",
    enabled: Boolean = true,
) {
    StepMarks(s.steps().indexOf(s.step) + 1, s.steps().size)
    // two lines at most fit the row
    Text(meta, style = T.meta.copy(lineHeight = 16.sp), color = C.fg4, maxLines = 2, modifier = Modifier.weight(1f))
    if (back) Btn("Back", on.back)
    Btn("Continue", on.next, kind = Kind.Primary, enabled = enabled)
}

/** One bar for each step the chosen role has, lit up to the current one. */
@Composable
private fun StepMarks(at: Int, of: Int) =
    Row(
        Modifier.semantics { contentDescription = "Step $at of $of" },
        horizontalArrangement = Arrangement.spacedBy(Space.s4),
    ) {
        repeat(of) {
            Box(
                Modifier.size(24.dp, 3.dp)
                    .clip(RoundedCornerShape(Radius.sm))
                    .background(if (it < at) C.fg else C.tint4)
            )
        }
    }

/** What an empty secret field does. */
private fun keep(stored: Boolean) = if (stored) "Empty: keep the stored one" else ""

/** A radio card (Role, Database): the ring, the title with its chip, the description. Selection fades in. */
@Composable
internal fun Choice(
    selected: Boolean,
    title: String,
    onClick: () -> Unit,
    chip: String? = null,
    body: AnnotatedString,
    titleColor: Color = C.fg,
) {
    val shape = RoundedCornerShape(Radius.cardSm)
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val ring by animateDpAsState(if (selected) 5.dp else 1.5.dp, Motion.spec(Motion.HOVER))
    Row(
        Modifier.fillMaxWidth()
            .clip(shape)
            .background(
                fade(
                    if (selected) C.field
                    else if (hover) C.surface2.copy(alpha = 0.55f) else C.surface.copy(alpha = 0.45f)
                )
            )
            .border(
                1.dp,
                fade(if (selected) Color.White.copy(alpha = 0.55f) else if (hover) C.tint4 else C.tint3),
                shape,
            )
            .hoverable(source)
            .selectable(selected, source, null, role = Role.RadioButton, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .padding(horizontal = Space.s16, vertical = Space.s12),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Box(Modifier.size(16.dp).border(ring, fade(if (selected) C.fg else C.fg5), CircleShape))
        Column(verticalArrangement = Arrangement.spacedBy(Space.s2)) {
            // as high as its chip, so the texts of two cards lie alike with and without one
            Row(Modifier.height(20.dp), verticalAlignment = Alignment.CenterVertically) {
                Text(title, style = T.body.copy(fontWeight = FontWeight.Medium), color = titleColor)
                if (chip != null) Tag(chip, modifier = Modifier.padding(start = Space.s8))
            }
            Text(body, style = T.bodySm, color = C.fg3)
        }
    }
}

/** The radio cards of a screen, one under the other. */
@Composable
internal fun Choices(content: @Composable ColumnScope.() -> Unit) =
    Column(verticalArrangement = Arrangement.spacedBy(Space.s10), content = content)

/** What Main PC means here: with a checkout found, both use the one task, so choosing it takes over. */
fun mainText(checkout: String?): String =
    if (checkout == null) "Runs Clark Core: the database, the Agents, voice and the tunnel your other devices reach."
    else
        "Takes over the Clark that runs from $checkout: its scheduled task then runs this installed copy. Its keys and config.json are kept; you choose the data folder next."

@Composable
private fun RoleStep(s: SetupState, on: SetupActions) =
    Page(
        "Set up this computer",
        foundText(s),
        { Footer(s, on, back = false, enabled = s.checked) },
    ) {
        Choices {
            Choice(
                s.choice == "main",
                "Main PC",
                { s.choice = "main" },
                chip = if (s.checkout != null) "Found" else null,
                body = AnnotatedString(mainText(s.checkout)),
            )
            Choice(
                s.choice == "device",
                "Device only",
                { s.choice = "device" },
                body =
                    AnnotatedString(
                        "Voice and screen control for Clark. Connects to your Main PC; nothing else is installed."
                    ),
            )
        }
    }

@Composable
private fun DatabaseStep(s: SetupState, on: SetupActions) =
    Page(
        "Database",
        "Where Clark keeps its tables.",
        { Footer(s, on, meta = s.databaseProblem().orEmpty(), enabled = s.databaseProblem() == null) },
    ) {
        Choices {
            Choice(
                !s.hosted,
                "Local in WSL",
                { s.hosted = false },
                chip = "Recommended",
                body = AnnotatedString("Supabase in its own WSL distro on this computer."),
            )
            Choice(
                s.hosted,
                "Hosted",
                { s.hosted = true },
                body =
                    AnnotatedString(
                        "A Supabase project you own. Asks for the project URL, the service key and the database password."
                    ),
            )
        }
        Column(Modifier.padding(top = GAP), verticalArrangement = Arrangement.spacedBy(Space.s14)) {
            if (s.hosted) {
                Input(
                    s.apiUrl,
                    { s.apiUrl = it },
                    Modifier.fillMaxWidth(),
                    label = "Data project URL",
                    placeholder = "https://<ref>.supabase.co",
                )
                Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                    Input(
                        s.accessToken,
                        { s.accessToken = it },
                        Modifier.weight(1f),
                        label = "Supabase access token",
                        secret = true,
                    )
                    Input(
                        s.dbPassword,
                        { s.dbPassword = it },
                        Modifier.weight(1f),
                        label = "Database password",
                        secret = true,
                        placeholder = keep(s.apiUrl.trim().trimEnd('/') == s.storedApi && s.has("db_url")),
                    )
                }
                Input(
                    s.serviceKey,
                    { s.serviceKey = it },
                    Modifier.fillMaxWidth(),
                    label = "Service role key",
                    secret = true,
                    placeholder = keep(s.apiUrl.trim().trimEnd('/') == s.storedApi && s.has("service_key")),
                )
            }
            s.dataDir?.let {
                Input(
                    it,
                    { v -> s.dataDir = v },
                    Modifier.fillMaxWidth(),
                    label = "Data folder",
                    enabled = !s.dataFixed,
                )
            }
        }
    }

@Composable
private fun SecretsStep(s: SetupState, on: SetupActions) =
    Page(
        "Secrets",
        "Stored in Windows Credential Manager on this computer. Clark never shows them again.",
        { Footer(s, on, meta = s.googleProblem().orEmpty(), enabled = s.googleProblem() == null) },
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s14)) {
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                Input(
                    s.clientId,
                    { s.clientId = it },
                    Modifier.weight(1f),
                    label = "Google OAuth client ID",
                    placeholder = keep(s.has("google.oauth_client")),
                )
                Input(
                    s.clientSecret,
                    { s.clientSecret = it },
                    Modifier.weight(1f),
                    label = "Client secret",
                    secret = true,
                )
            }
            Text(
                "From your own Google Cloud console. Connecting Google needs both, and only this installer asks for them. " +
                    "The redirect URI to register is shown after the sign-in.",
                style = T.bodySm,
                color = C.fg4,
            )
        }
    }

/** One row of the install list: done (check and time), running (spinner), failed (cross), or waiting (dot). */
@Composable
private fun WorkRow(w: Work, running: Boolean) {
    Row(
        Modifier.fillMaxWidth().hairline().heightIn(min = 34.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        // waiting dot, spinner, check or cross: one fades into the next
        val mark =
            when {
                w.failed -> 3
                w.ms != null -> 2
                running -> 1
                else -> 0
            }
        Crossfade(mark, Modifier.size(16.dp), Motion.spec(Motion.SCRIM)) { m ->
            Box(Modifier.size(16.dp), contentAlignment = Alignment.Center) {
                when (m) {
                    3 -> Icon(I.close, 14.dp, C.dangerFg)
                    2 -> Icon(I.check, 14.dp, C.ok)
                    1 -> Spinner()
                    else -> Box(Modifier.size(6.dp).clip(CircleShape).background(C.lineStrong))
                }
            }
        }
        Box(Modifier.weight(1f)) {
            Text(
                w.label,
                style = T.bodySm,
                color = fade(if (w.ms != null || running || w.failed) C.fg else C.fg4),
                modifier = Modifier.padding(vertical = Space.s8),
            )
            // A running step that counts ("45%"): a thin bar under its label that fills smoothly, in the row's height
            val p = w.progress?.removeSuffix("%")?.toFloatOrNull()?.div(100f)
            if (p != null && w.ms == null && !w.failed) {
                val k by animateFloatAsState(p.coerceIn(0f, 1f), Motion.spec(Motion.PANEL))
                Box(
                    Modifier.align(Alignment.BottomStart)
                        .padding(bottom = 1.dp)
                        .fillMaxWidth()
                        .height(2.dp)
                        .clip(RoundedCornerShape(1.dp))
                        .background(C.tint3)
                ) {
                    Box(Modifier.fillMaxHeight().fillMaxWidth(k).background(C.fg3))
                }
            }
        }
        val right =
            when {
                w.failed -> "failed"
                w.ms != null -> duration(w.ms!!)
                else -> w.progress ?: ""
            }
        Text(right, style = T.meta, color = if (w.failed) C.dangerFg else C.fg4)
    }
}

/**
 * The steps in order (the first that is neither done nor failed runs while [busy]) and under them the [last] line. Only
 * the rows scroll, and the one that runs or failed stays in view: a long list never hides the line.
 */
@Composable
internal fun ColumnScope.WorkList(works: List<Work>, busy: Boolean, last: String = "", failed: Boolean = false) {
    val running = works.indexOfFirst { it.ms == null && !it.failed }
    val at = works.indexOfFirst { it.failed || busy && it.ms == null }.takeIf { it >= 0 } ?: works.lastIndex
    val scroll = rememberScrollState()
    LaunchedEffect(at, works.size, scroll.maxValue) {
        if (works.isEmpty() || scroll.maxValue == Int.MAX_VALUE) return@LaunchedEffect // not laid out yet
        val row = (scroll.maxValue + scroll.viewportSize) / works.size
        scroll.animateScrollTo(((at + 1) * row - scroll.viewportSize).coerceIn(0, scroll.maxValue))
    }
    Column(Modifier.weight(1f, fill = false).verticalScroll(scroll)) {
        works.forEachIndexed { i, w -> WorkRow(w, running = busy && i == running) }
    }
    LastLine(last, failed)
}

fun duration(ms: Long): String {
    val s = (ms / 1000).coerceAtLeast(1)
    return if (s < 60) "$s s" else "${s / 60} m ${s % 60} s"
}

/** What a line of the log says: the text of a JSON line of `clark.setup`; any other line as it is. */
fun logText(line: String): String {
    val o = jsonObject(line) ?: return line
    return o.str("error") ?: o.str("log") ?: o.str("step") ?: o.str("next") ?: if ("done" in o) "Done." else line
}

/** The step's last line in the mono box (red edge when it failed); a long one scrolls in it. */
@Composable
private fun LastLine(last: String, failed: Boolean) {
    if (last.isEmpty()) return
    Text(
        logText(last),
        style = T.monoSm,
        color = if (failed) Color(0xFFC8A8A6) else C.fg4,
        modifier =
            Modifier.padding(top = Space.s12)
                .fillMaxWidth()
                .heightIn(max = 116.dp)
                .clip(RoundedCornerShape(Radius.xl))
                .background(C.field)
                .border(1.dp, if (failed) C.danger.copy(alpha = 0.3f) else C.tint3, RoundedCornerShape(Radius.xl))
                .verticalScroll(rememberScrollState())
                .padding(horizontal = Space.s12, vertical = Space.s10),
    )
}

@Composable
private fun InstallStep(s: SetupState, on: SetupActions) {
    val prefix = s.works.count { !it.fromJson }
    val meta = s.stepOf?.takeIf { !s.finished }?.let { (i, n) -> "Step ${prefix + i} of ${prefix + n}" } ?: ""
    Page(
        "Installing",
        "This takes a few minutes. You can leave it running.",
        { Footer(s, on, back = false, enabled = s.finished) },
        scroll = false,
    ) {
        WorkList(s.works, s.busy, s.last)
        if (meta.isNotEmpty()) Text(meta, style = T.meta, color = C.fg4, modifier = Modifier.padding(top = Space.s8))
    }
}

/** Board SetupFailWin: the list with the step that failed, its error line, the log, Copy log and Run again. */
@Composable
private fun Failed(s: SetupState, on: SetupActions) =
    Page(
        "Install stopped",
        "One step failed. Nothing is lost: every step is safe to run again.",
        {
            Btn("Copy log", { on.copy(s.log.joinToString("\n")) })
            Spacer(Modifier.weight(1f))
            Btn("Back", on.back)
            Btn("Run again", on.runAgain, kind = Kind.Primary)
        },
        scroll = false,
    ) {
        WorkList(s.works, s.busy, s.last, failed = true)
        Text(
            "Log: ${short(Place().log)}",
            style = T.meta,
            color = C.fg4,
            modifier = Modifier.padding(top = Space.s8),
        )
    }
