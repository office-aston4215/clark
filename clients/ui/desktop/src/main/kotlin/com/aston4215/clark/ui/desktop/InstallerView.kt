package com.aston4215.clark.ui.desktop

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.interaction.MutableInteractionSource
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
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.shape.CircleShape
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
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextDecoration
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.DpSize
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.window.Window
import androidx.compose.ui.window.WindowPosition
import androidx.compose.ui.window.application
import androidx.compose.ui.window.rememberWindowState
import com.aston4215.clark.ui.AuroraStrip
import com.aston4215.clark.ui.Btn
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.Icon
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.Kind
import com.aston4215.clark.ui.Logo
import com.aston4215.clark.ui.Motion
import com.aston4215.clark.ui.Radius
import com.aston4215.clark.ui.Space
import com.aston4215.clark.ui.Spinner
import com.aston4215.clark.ui.T
import com.aston4215.clark.ui.rememberAurora
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

class InstallerActions(
    val start: () -> Unit = {},
    val cancel: () -> Unit = {},
    val back: () -> Unit = {},
    val runAgain: () -> Unit = {},
    val copy: (String) -> Unit = {},
    val open: () -> Unit = {},
    val uninstallInstead: () -> Unit = {},
    val resume: () -> Unit = {},
    val setup: SetupActions = SetupActions(),
)

/**
 * The 640 x 480 frameless window of boards ReinstallWin and UninstallWin; [setupOnly] goes straight to the setup steps
 * (`--setup`: the files are in place). Closing is refused while a step runs (its close mark is off then).
 */
fun installerWindow(installer: Installer, setupOnly: Boolean = false) = application {
    remember { readMotion() }
    val s = installer.s
    val state = rememberWindowState(size = DpSize(640.dp, 480.dp), position = WindowPosition(Alignment.Center))
    Window(
        onCloseRequest = { if (!s.working) exitApplication() },
        state = state,
        undecorated = true,
        transparent = true,
        resizable = false,
        icon = WindowIcon,
        title = if (s.flow == Flow.Uninstall) "Clark Uninstaller" else "Clark Installer",
    ) {
        val scope = rememberCoroutineScope()
        var driver by remember { mutableStateOf<SetupDriver?>(null) }
        // A fresh install goes on to its setup in this card (every step but the sign-in); Open Clark then signs in.
        suspend fun afterInstall(ok: Boolean) {
            if (!ok || s.flow != Flow.Install || installer.place.test) return
            val setup = SetupState(part = Part.Installer)
            val d =
                SetupDriver(
                    installer.place.install,
                    setup,
                    scope,
                    installer.place,
                    finished = {
                        if (!s.busy)
                            scope.launch {
                                s.busy = true
                                s.elapsed += setup.spent
                                withContext(Dispatchers.IO) {
                                    runCatching { installer.registerAgain() }.onFailure { s.say("${it.message}") }
                                }
                                s.busy = false
                                s.screen = Screen.Done
                            }
                    },
                )
            driver = d
            s.setup = setup
            s.screen = Screen.Setup
            d.prepare()
        }
        fun run(work: suspend () -> Boolean) = scope.launch { afterInstall(work()) }
        LaunchedEffect(s.flow) {
            withContext(Dispatchers.IO) {
                runCatching { installer.prepare() }
                    .onFailure {
                        s.unread = it.message ?: it::class.simpleName
                        s.say("Failed: ${s.unread}")
                    }
            }
            if (setupOnly) afterInstall(true) else if (s.flow == Flow.Install) run { installer.start() }
        }
        ClarkTheme {
            Box {
                InstallerView(
                    s,
                    InstallerActions(
                        start = { if (asksFirst(s)) s.screen = Screen.Confirm else run { installer.start() } },
                        cancel = ::exitApplication,
                        back = { s.screen = Screen.Choose },
                        runAgain = { run { installer.again() } },
                        setup = driver?.actions ?: SetupActions(),
                        copy = ::copyText,
                        open = {
                            installer.open()
                            exitApplication()
                        },
                        uninstallInstead = {
                            s.flow = Flow.Uninstall
                            s.screen = Screen.Choose
                        },
                        resume = {
                            run {
                                s.busy = true
                                installer.resume().also {
                                    s.busy = false
                                    if (it) exitApplication()
                                }
                            }
                        },
                    ),
                    close = { if (!s.working) exitApplication() },
                )
                WindowDraggableArea(Modifier.fillMaxWidth().height(32.dp).padding(end = 46.dp)) {
                    Box(Modifier.fillMaxSize())
                }
            }
        }
    }
}

private val shape = RoundedCornerShape(Radius.lg)

/** Boards ReinstallWin (W-71) and UninstallWin (W-72): the still aurora under a fade, the header, the state. */
@Composable
fun InstallerView(s: InstallerState, on: InstallerActions = InstallerActions(), close: () -> Unit = {}) {
    Box(Modifier.size(640.dp, 480.dp).clip(shape).background(C.black).border(1.dp, C.lineSolid, shape)) {
        // The board's still aurora: 948 x 852 sliced into the window (centred), half opacity, then the fade.
        rememberAurora()?.let {
            Box(Modifier.fillMaxWidth().requiredHeight(575.dp).offset(y = (-47.5).dp)) {
                AuroraStrip(it, { 0f }, Modifier.alpha(0.5f), still = true)
            }
        }
        Box(
            Modifier.fillMaxSize()
                .background(
                    Brush.verticalGradient(
                        0f to Color.Black.copy(alpha = 0.2f),
                        0.45f to Color.Black.copy(alpha = 0.85f),
                        0.7f to Color.Black,
                        1f to Color.Black,
                    )
                )
        )
        IconBtn(
            I.closeWindow,
            if (s.working) "Close (after this step)" else "Close",
            close,
            Modifier.align(Alignment.TopEnd).width(46.dp).height(32.dp),
            size = 32.dp,
            iconSize = 10.dp,
            shape = RectangleShape,
            color = if (s.working) C.fg5 else C.fg3,
            enabled = !s.working,
        )
        Row(
            Modifier.offset(28.dp, 22.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s10),
        ) {
            Box(
                Modifier.size(40.dp)
                    .clip(RoundedCornerShape(Radius.xl))
                    .background(C.black)
                    .border(1.dp, C.lineSolid, RoundedCornerShape(Radius.xl)),
                contentAlignment = Alignment.Center,
            ) {
                Logo()
            }
            Text(
                if (s.flow == Flow.Uninstall) "Clark Uninstaller" else "Clark Installer",
                style = T.bodySm.copy(fontWeight = FontWeight.SemiBold),
                color = C.fg,
            )
        }
        // Each screen comes in with a short fade and a slide from the side it lies on (back: from the left).
        AnimatedContent(
            s.screen to s.flow,
            Modifier.padding(start = Space.s28, end = Space.s28, top = 92.dp, bottom = Space.s24).fillMaxSize(),
            transitionSpec = {
                val back = targetState.first.ordinal < initialState.first.ordinal
                (fadeIn(Motion.spec(Motion.PAGE)) +
                    slideInHorizontally(Motion.spec(Motion.PANEL)) { (if (back) -it else it) / 16 }) togetherWith
                    fadeOut(Motion.spec(Motion.PAGE))
            },
        ) { (screen, flow) ->
            Column(Modifier.fillMaxSize()) {
                when (screen) {
                    Screen.Choose -> if (flow == Flow.Uninstall) UninstallChoose(s, on) else UpdateChoose(s, on)
                    Screen.Confirm -> Confirm(s, on)
                    Screen.Working -> Working(s)
                    Screen.Setup -> s.setup?.let { SetupCard(it, on.setup) }
                    Screen.Done ->
                        if (flow == Flow.Uninstall)
                            Finished(
                                goneWords(s),
                                T.para,
                                Modifier.padding(top = Space.s8).widthIn(max = 440.dp),
                                "Close",
                                on.cancel,
                            )
                        else Finished(doneWords(s), T.bodySm, Modifier.padding(top = Space.s6), "Open Clark", on.open)
                    Screen.Failed -> Failed(s, on)
                }
            }
        }
    }
}

/** What an update does here: a device has no migrations, and where setup never finished only the files change. */
fun updateText(s: InstallerState): String =
    "Replaces the program files" +
        when (s.role) {
            "main" ->
                ", syncs the environment and ${if (s.migrations == 0) "checks the migrations" else "applies ${plural(s.migrations, "new migration")}"}."
            "device" -> " and syncs the environment."
            else -> "."
        }

@Composable
private fun UpdateChoose(s: InstallerState, on: InstallerActions) {
    Page(
        "Clark ${s.installed} is installed",
        "This is Clark ${s.version}. Clark pauses while its files change; your data is not touched.",
        {
            Text(
                "Uninstall instead…",
                style = T.bodySm.copy(textDecoration = TextDecoration.Underline),
                color = C.fg4,
                modifier =
                    Modifier.clickable(remember { MutableInteractionSource() }, null, onClick = on.uninstallInstead),
            )
            Spacer(Modifier.weight(1f))
            Btn("Cancel", on.cancel)
            Btn(
                if (s.repair) "Repair" else if (s.older) "Install older version" else "Update",
                on.start,
                kind = Kind.Primary,
            )
        },
    ) {
        if (s.repair)
            Choice(
                true,
                "Repair ${s.version}",
                {},
                body =
                    AnnotatedString(
                        "Puts back every program file${if (s.role == null) "" else " and registers the scheduled task again"}."
                    ),
            )
        else
            Choice(
                true,
                if (s.older) "Install older version ${s.version}" else "Update to ${s.version}",
                {},
                body = AnnotatedString(updateText(s)),
            )
    }
}

/** "The data folder (2.1 GB), 14 keys in Credential Manager and the WSL database": what this computer holds. */
fun kept(f: Facts?): String {
    if (f == null) return "Your data stays."
    val parts = buildList {
        add("The data folder (${bytes(f.bytes)})")
        if (f.keys > 0) add("${plural(f.keys, "key")} in Credential Manager")
        if (f.distro) add("the WSL database")
    }
    val list = if (parts.size == 1) parts[0] else parts.dropLast(1).joinToString(", ") + " and " + parts.last()
    return "$list ${if (parts.size == 1) "stays" else "stay"}. Installing again picks them up."
}

@Composable
private fun UninstallChoose(s: InstallerState, on: InstallerActions) {
    Page(
        "Uninstall Clark",
        "The scheduled tasks and program files are removed. Choose what happens to your data.",
        {
            // The keys and the WSL distro take a moment to count (the data folder may be large): Uninstall waits for
            // them.
            if (s.facts == null && s.unread == null) {
                Spinner(12.dp, C.fg3)
                Text("Checking what this computer holds…", style = T.bodySm, color = C.fg4)
            }
            Spacer(Modifier.weight(1f))
            Btn("Cancel", on.cancel)
            Btn("Uninstall", on.start, kind = Kind.Primary, enabled = s.facts != null)
        },
    ) {
        Choices {
            Choice(!s.everything, "Keep my data", { s.everything = false }, body = AnnotatedString(kept(s.facts)))
            Choice(
                s.everything,
                "Remove everything",
                { s.everything = true },
                titleColor = C.dangerFg,
                body =
                    AnnotatedString(
                        "Also deletes ${if (s.facts?.foreign == true) "" else "the data folder, "}the keys${if (s.facts?.distro == false) "" else " and the $DISTRO WSL distro"}. ${stays(s.facts)}"
                            .trim()
                    ),
            )
        }
        val unread = s.unread
        if (s.facts == null && unread != null)
            Text(
                "Could not check what this computer holds: $unread",
                style = T.bodySm,
                color = C.dangerFg,
                modifier = Modifier.padding(top = Space.s12),
            )
    }
}

private val mono = SpanStyle(fontFamily = FontFamily.Monospace, fontSize = 12.sp)

@Composable
private fun Confirm(s: InstallerState, on: InstallerActions) {
    if (s.flow == Flow.Update) {
        Page(
            "Install older version ${s.version}?",
            "Clark ${s.installed} is newer. Its database keeps the newer tables, and the older Clark may not work with them. Make a backup first.",
            {
                Spacer(Modifier.weight(1f))
                Btn("Back", on.back)
                Btn("Install older version", on.start, kind = Kind.Danger)
            },
        ) {}
        return
    }
    Page(
        "Remove everything?",
        "This cannot be undone. Clark's data and keys on this computer are deleted.",
        {
            Spacer(Modifier.weight(1f))
            Btn("Back", on.back)
            Btn("Remove everything", on.start, kind = Kind.Danger)
        },
    ) {
        val f = s.facts
        val box = RoundedCornerShape(Radius.x2)
        Text(
            buildAnnotatedString {
                if (f != null) {
                    if (f.foreign) append("Clark's settings")
                    else {
                        withStyle(mono) { append(f.data) }
                        append(" · ${bytes(f.bytes)}")
                    }
                    if (f.keys > 0) append("\n${plural(f.keys, "key")} in Credential Manager")
                    if (f.distro) {
                        append("\nWSL distro ")
                        withStyle(mono) { append(DISTRO) }
                    }
                    stays(f).takeIf { it.isNotEmpty() }?.let { append("\n$it") }
                }
            },
            style = T.para,
            color = C.fg3,
            modifier =
                Modifier.fillMaxWidth()
                    .clip(box)
                    .background(C.danger.copy(alpha = 0.06f))
                    .border(1.dp, C.danger.copy(alpha = 0.35f), box)
                    .padding(horizontal = Space.s14, vertical = Space.s12),
        )
    }
}

@Composable
private fun Working(s: InstallerState) {
    val (title, sub) =
        when (s.flow) {
            Flow.Install -> "Installing" to "Clark goes to %LOCALAPPDATA%\\Programs\\Clark. Its setup follows here."
            Flow.Update ->
                (if (s.repair) "Repairing" else "Updating") to
                    "Do not turn off this computer. Clark resumes by itself when this finishes."
            Flow.Uninstall -> "Uninstalling" to "Clark stops and its files are removed."
        }
    Page(
        title,
        sub,
        {
            if (s.flow == Flow.Update)
                Text("No process runs new code on the old tables.", style = T.bodySm, color = C.fg4)
        },
        scroll = false,
    ) {
        WorkList(s.works, s.busy)
    }
}

/** A done screen: the check, its title and line, and its one button. */
@Composable
private fun ColumnScope.Finished(
    words: Pair<String, String>,
    lineStyle: TextStyle,
    lineModifier: Modifier,
    button: String,
    onClick: () -> Unit,
) {
    val (title, line) = words
    // Lifted a little: centred under the header, the group sat low in the window (owner, 2026-12-21)
    Column(
        Modifier.fillMaxWidth().weight(1f).padding(bottom = Space.s48),
        verticalArrangement = Arrangement.Center,
        horizontalAlignment = Alignment.CenterHorizontally,
    ) {
        Box(Modifier.size(48.dp).border(1.5.dp, C.ok, CircleShape), contentAlignment = Alignment.Center) {
            Icon(I.check, 22.dp, C.ok)
        }
        Text(
            title,
            style = T.title2.copy(fontSize = 20.sp, letterSpacing = 0.sp),
            color = C.fg,
            modifier = Modifier.padding(top = Space.s14),
        )
        Text(line, style = lineStyle, color = C.fg3, textAlign = TextAlign.Center, modifier = lineModifier)
    }
    FooterRow {
        Spacer(Modifier.weight(1f))
        Btn(button, onClick, kind = Kind.Primary)
    }
}

private fun pausing(s: InstallerState) = s.flow == Flow.Update && s.works.firstOrNull()?.failed == true

/** An update that failed while pausing changed no file yet: Clark can simply start again. */
fun canResume(s: InstallerState): Boolean = pausing(s) && !s.mixed && !s.restored

/** What a stopped update left; null: the last line of the log says it. */
fun pausedLine(s: InstallerState): String? =
    when {
        s.restored || (pausing(s) && s.mixed) -> null
        canResume(s) -> "No file was changed: Resume Clark starts it again."
        else -> "Clark stays paused until the update runs again."
    }

/** Board SetupFailWin's pattern in this window: the rows with the step that failed, its last line, the log. */
@Composable
private fun Failed(s: InstallerState, on: InstallerActions) {
    val (title, sub) =
        when (s.flow) {
            Flow.Install ->
                "Install stopped" to "One step failed. Nothing was started; Run again continues from that step."
            Flow.Update -> "Update stopped" to "One step failed, so no process runs new code on the old tables."
            Flow.Uninstall -> "Uninstall stopped" to "One step failed. Run again continues from that step."
        }
    Page(
        title,
        sub,
        {
            Btn("Copy log", { on.copy(s.log.joinToString("\n")) })
            Spacer(Modifier.weight(1f))
            if (s.flow == Flow.Update) Btn("Close", on.cancel, enabled = !s.busy)
            if (canResume(s)) Btn("Resume Clark", on.resume, enabled = !s.busy)
            Btn("Run again", on.runAgain, kind = Kind.Primary, enabled = !s.busy)
        },
        scroll = false,
    ) {
        WorkList(s.works, s.busy, s.last, failed = true)
        val left = if (s.flow == Flow.Update) pausedLine(s) else null
        val log = s.logFile?.let { "Log: ${short(it)}" }
        Text(
            listOfNotNull(left, log).joinToString(" "),
            style = T.meta,
            color = C.fg4,
            modifier = Modifier.padding(top = Space.s8),
        )
    }
}
