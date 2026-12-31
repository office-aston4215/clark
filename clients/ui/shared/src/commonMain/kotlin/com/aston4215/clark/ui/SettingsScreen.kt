package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedContent
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.slideInHorizontally
import androidx.compose.animation.slideOutHorizontally
import androidx.compose.animation.togetherWith
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.hoverable
import androidx.compose.foundation.interaction.MutableInteractionSource
import androidx.compose.foundation.interaction.collectIsHoveredAsState
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.compositionLocalOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.backhandler.BackHandler
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.input.pointer.PointerIcon
import androidx.compose.ui.input.pointer.pointerHoverIcon
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.role
import androidx.compose.ui.semantics.selected
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject

/**
 * The pages of Settings by what they are for (D-FP): [group] is their caption, [settings] the names the search finds.
 */
enum class SettingsPage(
    val group: String,
    val label: String,
    val glyph: Glyph,
    val about: String,
    vararg val settings: String,
) {
    Keys(
        "Models",
        "Accounts and keys",
        I.key,
        "Drag to set the order. When one is limited, the next of the same provider takes over.",
        "Anthropic key",
        "OpenAI key",
        "ChatGPT sign-in",
        "Google key",
        "ElevenLabs key",
        "Azure key",
        "Web search model",
    ),
    Local(
        "Models",
        "Local models",
        I.chip,
        "Models that run on the Main PC, by purpose.",
        "Embedding",
        "Reranking",
        "Local LLM",
        "Speech recognition",
        "Add a model file or URL",
        "Compute device for each purpose",
    ),
    Voice(
        "Voice and calls",
        "Voice",
        I.wave,
        "Providers for speech, in order of use. The next one takes over if the first fails.",
        "Speech recognition (STT)",
        "Speech synthesis (TTS)",
        "Voice of Clark",
        "Latency",
    ),
    Calls(
        "Voice and calls",
        "Calls and alerts",
        I.handset,
        "How an important report reaches you while it stays unread.",
        "Voice report after",
        "Ring for",
        "Call again after",
        "Quiet hours",
        "During calendar events",
        "Places for voice reports",
        "Test alert",
        "Connection timeout of a call",
        "Silence in a call",
    ),
    Memory(
        "Automation",
        "Memory",
        I.memory,
        "What each session starts with, and how new memories are extracted.",
        "Context size",
        "Extraction model",
        "Request limit for connected apps",
        "Episodes in context",
        "Facts in context",
        "Entities in context",
        "Contradictions in context",
    ),
    Tasks(
        "Automation",
        "Tasks",
        I.tasks,
        "What happens when a task stalls, and the time zone of schedules.",
        "Stalled tasks",
        "Restart limit",
        "Time zone",
        "Stall timeout",
        "Report a long exchange after",
        "Webhook URL",
    ),
    Backup(
        "System",
        "Backup",
        I.archive,
        "A daily encrypted backup of the database and the saved keys.",
        "Backup time",
        "Backups to keep",
        "Restore a backup",
        "Recovery key",
        "Import a recovery key",
        "Test a restore",
    ),
    History("System", "History", I.clock, "Changes, approvals and actions, newest first.", "Audit log"),
}

/** What the search finds for [query]: the settings and the page each is on, by the setting's or the page's name. */
fun findSettings(query: String): List<Pair<String, SettingsPage>> =
    SettingsPage.entries
        .flatMap { p -> p.settings.map { it to p } }
        .filter { (s, p) -> "$s ${p.label}".contains(query.trim(), ignoreCase = true) }

/**
 * Settings (D-FP, boards W-60a and A-60a). Windows: the pages and their search at the left, the page as one card of the
 * window's height. The phone: a list that opens each page, and the app's own screens ([Shell.extra]) under "This
 * phone".
 */
@Composable
fun SettingsScreen(client: UiClient, open: SettingsPage? = null) {
    val models = watched(client, "models") { it }
    val settings = watched(client, "settings") { it }
    // One runner above the pages: a field left by leaving its page is still saved.
    val v = SettingValues(rememberOps(client), settings?.obj("settings"))
    if (isPhone()) PhoneSettings(client, models, v, open)
    else WideSettings(client, models, v, open ?: SettingsPage.Keys)
}

/** True while connected: a one-time read keyed on it runs again after each reconnect. */
@Composable
internal fun connected(client: UiClient): Boolean = client.connection.collectAsState().value is Connection.Connected

@Composable
private fun WideSettings(client: UiClient, models: JsonObject?, v: SettingValues, start: SettingsPage) {
    var page by remember { mutableStateOf(start) }
    var query by remember { mutableStateOf("") }
    val open: (SettingsPage) -> Unit = {
        page = it
        query = ""
        v.ops.problem = null
    }
    val focus = LocalFocusManager.current
    Row(
        Modifier.fillMaxSize().padding(start = Space.s28, end = Space.s28, top = Space.s22, bottom = Space.s28),
        horizontalArrangement = Arrangement.spacedBy(Space.s20),
    ) {
        Column(Modifier.width(200.dp).fillMaxHeight()) {
            Text(
                "Settings",
                style = T.pageTitle.copy(shadow = shadowed),
                color = C.fg,
                modifier = Modifier.padding(start = Space.s10, bottom = Space.s14).semantics { heading() },
            )
            SearchField(
                query,
                { query = it },
                "Find a setting",
                Modifier.fillMaxWidth(),
                onSearch = { findSettings(query).firstOrNull()?.let { open(it.second) } },
            )
            Box(Modifier.padding(horizontal = Space.s10)) { Stale(client, "models", "settings", "backup", "catalog") }
            Column(
                Modifier.weight(1f).verticalScroll(rememberScrollState()).padding(top = Space.s10),
                verticalArrangement = Arrangement.spacedBy(Space.s2),
            ) {
                if (query.isNotBlank()) Results(query, open)
                else
                    SettingsPage.entries
                        .groupBy { it.group }
                        .entries
                        .forEachIndexed { i, (group, pages) ->
                            Text(
                                group,
                                style = T.meta,
                                color = C.fg4,
                                modifier =
                                    Modifier.padding(
                                        start = Space.s10,
                                        end = Space.s10,
                                        top = if (i == 0) Space.s8 else Space.s16,
                                        bottom = Space.s4,
                                    ),
                            )
                            for (p in pages) NavItem(
                                p,
                                p == page,
                                warn = p == SettingsPage.Keys && limitedKeys(models).isNotEmpty(),
                            ) {
                                open(p)
                            }
                        }
            }
        }
        val card = RoundedCornerShape(Radius.card)
        // The card is as high as the window whatever the page holds (owner's order); the page scrolls inside it.
        BoxWithConstraints(Modifier.weight(1f).fillMaxHeight().glass(card, C.glassSheet, sheetBrush)) {
            CompositionLocalProvider(LocalNarrow provides (maxWidth < 670.dp)) {
                FadeSwap(page, Modifier.fillMaxSize()) { shown ->
                    Column(
                        Modifier.fillMaxSize()
                            .verticalScroll(rememberScrollState())
                            .pointerInput(Unit) {
                                detectTapGestures { focus.clearFocus() }
                            } // a press beside a field leaves it, which saves it
                            .padding(
                                start = Space.s28,
                                end = Space.s28,
                                top = Space.s24,
                                bottom = if (LocalFolded.current) 80.dp else Space.s24,
                            )
                    ) {
                        PageOf(shown, client, models, v)
                    }
                }
            }
        }
    }
}

/** The Windows card is too narrow for a key's name, meters and state on one line. */
private val LocalNarrow = compositionLocalOf { false }

/**
 * Lay out one under the other: on the phone, and in a narrow Windows card. Type and touch sizes follow [isPhone] alone.
 */
@Composable internal fun stacked(): Boolean = isPhone() || LocalNarrow.current

@Composable
private fun NavItem(p: SettingsPage, on: Boolean, warn: Boolean, onClick: () -> Unit) {
    val source = remember { MutableInteractionSource() }
    val hover by source.collectIsHoveredAsState()
    val shape = RoundedCornerShape(Radius.lg)
    val color = fade(if (on || hover) C.fg else C.fg3)
    Row(
        Modifier.fillMaxWidth()
            .height(32.dp)
            .focusRing(source, shape)
            .clip(shape)
            .background(fade(if (on) C.tint3 else if (hover) C.tint1 else Color.Transparent))
            .hoverable(source)
            .clickable(source, null, role = Role.Tab, onClick = onClick)
            .pointerHoverIcon(PointerIcon.Hand)
            .semantics { selected = on }
            .padding(horizontal = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        Icon(p.glyph, 16.dp, color)
        Text(p.label, style = T.bodySm, color = color, maxLines = 1, modifier = Modifier.weight(1f))
        if (warn) Dot(C.warn, modifier = Modifier.semanticsLabel("A key is limited"))
    }
}

@Composable
private fun ColumnScope.Results(query: String, open: (SettingsPage) -> Unit) {
    val found = findSettings(query)
    if (found.isEmpty())
        Text(
            "No setting has that name.",
            style = T.bodySm,
            color = C.fg3,
            modifier = Modifier.padding(horizontal = Space.s10, vertical = Space.s8),
        )
    for ((name, page) in found.take(10)) Column(
        Modifier.fillMaxWidth()
            .pressRow({ open(page) }, RoundedCornerShape(Radius.lg))
            .heightIn(min = if (isPhone()) 48.dp else 0.dp)
            .padding(horizontal = Space.s10, vertical = Space.s8)
    ) {
        Text(name, style = rowText(), color = C.fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(page.label, style = T.meta, color = C.fg3, maxLines = 1)
    }
    if (found.size > 10)
        Text(
            "First 10 of ${found.size}. Type more of the name.",
            style = T.meta,
            color = C.fg3,
            modifier = Modifier.padding(horizontal = Space.s10, vertical = Space.s8),
        )
}

/**
 * A page's head and its parts. Windows: the name over a sentence, the main [action] at the right. The phone: the name
 * beside Back, then the sentence and the action over the page's width.
 */
@Composable
internal fun PageFrame(
    page: SettingsPage,
    problem: String?,
    action: (@Composable (Modifier) -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    if (isPhone()) {
        Text(page.about, style = T.bodySm.copy(shadow = shadowed), color = C.fg3)
        ProblemLine(problem)
        action?.invoke(Modifier.fillMaxWidth())
        Column(verticalArrangement = Arrangement.spacedBy(Space.s12), content = content)
        return
    }
    Row(Modifier.fillMaxWidth().padding(bottom = Space.s20), horizontalArrangement = Arrangement.spacedBy(Space.s20)) {
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(Space.s4)) {
            Text(page.label, style = T.title3, color = C.fg, modifier = Modifier.semantics { heading() })
            Text(page.about, style = T.bodySm, color = C.fg3)
        }
        action?.invoke(Modifier)
    }
    ProblemLine(problem)
    Column(
        verticalArrangement =
            Arrangement.spacedBy(
                if (page == SettingsPage.Keys) Space.s16 else if (page == SettingsPage.History) Space.s20 else Space.s28
            ),
        content = content,
    )
}

@Composable
private fun PageOf(page: SettingsPage, client: UiClient, models: JsonObject?, v: SettingValues) {
    when (page) {
        SettingsPage.Keys -> KeysPage(client, models, v)
        SettingsPage.Local -> LocalPage(client, models)
        SettingsPage.Voice -> VoicePage(client, models)
        SettingsPage.Calls -> CallsPage(client, v)
        SettingsPage.Memory -> MemoryPage(client, v)
        SettingsPage.Tasks -> TasksPage(client, v)
        SettingsPage.Backup -> BackupPage(client, v)
        SettingsPage.History -> HistoryPage(client)
    }
}

@Composable
@OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)
private fun PhoneSettings(client: UiClient, models: JsonObject?, v: SettingValues, start: SettingsPage?) {
    var sub by remember { mutableStateOf(start) }
    val focus = LocalFocusManager.current
    BackHandler(enabled = sub != null) { sub = null }
    LaunchedEffect(sub) { v.ops.problem = null }
    // A page slides in from the right and back out to it, as the phone's own settings do.
    AnimatedContent(
        sub,
        transitionSpec = {
            val way = if (targetState != null) 1 else -1
            (slideInHorizontally(Motion.spec(Motion.PANEL)) { way * it / 4 } +
                fadeIn(Motion.spec(Motion.SCRIM))) togetherWith
                (slideOutHorizontally(Motion.spec(Motion.PANEL)) { -way * it / 4 } + fadeOut(Motion.spec(Motion.HOVER)))
        },
    ) { shown ->
        if (shown == null) PhoneList(client, models, v) { sub = it }
        else
            PhoneBack({ sub = null }) {
                PageColumn(Modifier.pointerInput(Unit) { detectTapGestures { focus.clearFocus() } }) {
                    PageHeader(shown.label)
                    Stale(client, "models", "settings", "backup", "catalog")
                    PageOf(shown, client, models, v)
                }
            }
    }
}

@Composable
private fun PhoneList(client: UiClient, models: JsonObject?, v: SettingValues, open: (SettingsPage) -> Unit) {
    val shell = LocalShell.current
    val ops = rememberOps(client)
    var query by remember { mutableStateOf("") }
    var last by remember { mutableStateOf<JsonObject?>(null) }
    val newest = watched(client, "backup") { it }?.rows("backups")?.firstOrNull()
    val on = connected(client)
    LaunchedEffect(on) {
        if (!on) return@LaunchedEffect
        ops.run("audit.page", args("limit" to 1)) { last = it.rows("rows").firstOrNull() }
    }
    fun span(key: String) = v.text(key)?.takeIf(String::isNotEmpty)?.let(::spanWords)
    fun sub(page: SettingsPage): String? =
        when (page) {
            SettingsPage.Keys ->
                models?.let { m ->
                    val limited = limitedKeys(m)
                    plural(m.rows("keys").size, "key") +
                        if (limited.isEmpty()) ""
                        else
                            ", ${limited.size} limited until ${atWhen(limited.mapNotNull(::limitedUntil).minOrNull().orEmpty())}"
                }
            SettingsPage.Local ->
                models?.let { m ->
                    val compute = m.obj("compute")
                    val llm = compute?.obj("current")?.str("llm")
                    listOfNotNull(
                            plural(m.rows("models").size, "model"),
                            if (compute?.obj("cpu_instead")?.str("llm") != null) "CPU"
                            else compute?.rows("devices")?.firstOrNull { it.str("id") == llm }?.str("name"),
                        )
                        .joinToString(", ")
                }
            SettingsPage.Voice ->
                models?.obj("voice")?.let { o ->
                    listOfNotNull(o.rows("stt").firstOrNull(), o.rows("tts").firstOrNull())
                        .map(::voiceProvider)
                        .distinct()
                        .joinToString(", ")
                }
            SettingsPage.Calls -> span("notify.ladder_seconds")?.let { "Voice report or call after $it" }
            SettingsPage.Memory ->
                v.values?.let { "Context size: ${contextSize(it.obj("memory.bundle"))?.label ?: "Custom"}" }
            SettingsPage.Tasks ->
                v.text("schedules.default_timezone")?.takeIf(String::isNotEmpty)?.let { "Time zone: ${cityOf(it)}" }
            SettingsPage.Backup ->
                newest?.let { b -> whenMade(b) + if (b.str("failed_check") != null) ", failed its check" else "" }
            SettingsPage.History ->
                last?.str("at")?.let { "Last change ${if (dayLabel(it) == "Today") clockTime(it) else dayAndTime(it)}" }
        }
    PageColumn {
        PageHeader("Settings")
        Stale(client, "models", "settings", "backup", "catalog")
        SearchField(
            query,
            { query = it },
            "Find a setting",
            Modifier.fillMaxWidth().height(44.dp),
            onSearch = { findSettings(query).firstOrNull()?.let { open(it.second) } },
        )
        if (query.isNotBlank())
            Column(Modifier.fillMaxWidth().glass().padding(horizontal = Space.s6, vertical = Space.s8)) {
                Results(query, open)
            }
        else {
            for ((group, pages) in SettingsPage.entries.groupBy { it.group }) Section(group, Modifier.fillMaxWidth()) {
                pages.forEachIndexed { i, p ->
                    ListLine(
                        p.glyph,
                        p.label,
                        sub(p),
                        if (p == SettingsPage.Keys && limitedKeys(models).isNotEmpty()) C.warn else C.fg3,
                        i == 0,
                    ) {
                        open(p)
                    }
                }
            }
            if (shell.extra.isNotEmpty())
                Section("This phone", Modifier.fillMaxWidth()) {
                    shell.extra.forEachIndexed { i, (label, action) ->
                        ListLine(I.shield, label, null, C.fg3, i == 0, onClick = action)
                    }
                }
        }
    }
}

@Composable
internal fun ListLine(
    glyph: Glyph,
    label: String,
    sub: String?,
    subColor: Color,
    first: Boolean,
    brand: Brand? = null,
    onClick: () -> Unit,
) =
    Row(
        Modifier.fillMaxWidth().hairline(!first).pressRow(onClick).heightIn(min = 60.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s14),
    ) {
        if (brand != null) BrandMark(brand, 18.dp) else Icon(glyph, 18.dp, C.fg3)
        Column(Modifier.weight(1f)) {
            Text(label, style = T.lead, color = C.fg, maxLines = 1)
            if (sub != null) Text(sub, style = T.meta, color = subColor, maxLines = 1, overflow = TextOverflow.Ellipsis)
        }
        Icon(I.chevronRight, 14.dp, C.fg4)
    }

// --- pieces the pages share

/** The note under a secret field: a lock and what happens to the value (board W-43). */
@Composable
internal fun SealedNote(text: String = "Sealed on this device and not shown again. Clark uses it to sign in.") {
    Row(horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
        Box(Modifier.height(18.dp), Alignment.Center) { Icon(I.lock, 12.dp, C.fg3) } // on the first line
        Text(text, style = T.meta, color = C.fg3)
    }
}

/** Seconds as a page says them: "300" is "5 minutes", "90" is "90 seconds"; a fraction stays as it is. */
internal fun spanWords(seconds: String): String {
    val (n, unit) =
        spanOf(seconds.toIntOrNull() ?: return "$seconds seconds", listOf(TimeUnit.Seconds, TimeUnit.Minutes))
    return "$n ${if (n == 1) unit.label.dropLast(1) else unit.label}"
}

/** "Today 04:00", "Yesterday 04:00", "Dec 18 04:00". */
fun dayAndTime(iso: String): String {
    val day = dayLabel(iso)
    return "${if (day == "Today" || day == "Yesterday") day else monthDay(iso)} ${clockTime(iso)}"
}

/** [dayAndTime] inside a sentence: "today 04:00". */
fun atWhen(iso: String): String = dayAndTime(iso).replace("Today", "today").replace("Yesterday", "yesterday")
