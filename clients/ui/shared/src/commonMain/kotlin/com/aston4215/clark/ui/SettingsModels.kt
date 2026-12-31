package com.aston4215.clark.ui

import androidx.compose.animation.AnimatedVisibility
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.expandVertically
import androidx.compose.animation.fadeIn
import androidx.compose.animation.fadeOut
import androidx.compose.animation.shrinkVertically
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.rotate
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.platform.LocalClipboardManager
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.em
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

val KEY_PROVIDERS = listOf("anthropic", "openai", "google", "elevenlabs", "azure")
private val PROVIDER_NAMES =
    mapOf(
        "anthropic" to "Anthropic",
        "openai" to "OpenAI",
        "google" to "Google",
        "elevenlabs" to "ElevenLabs",
        "azure" to "Azure",
    )

fun providerName(p: String?): String = PROVIDER_NAMES[p] ?: p.orEmpty()

/** "412 MB", "1.4 GB", "2 MB" (board sizes). */
fun size(bytes: Long): String =
    when {
        bytes >= 1_000_000_000 -> {
            val d = (bytes + 50_000_000) / 100_000_000
            "${d / 10}.${d % 10} GB"
        }
        else -> "${(bytes + 500_000) / 1_000_000} MB"
    }

/** A write-only field: its text is masked and only ever sent sealed. */
@Composable
fun Secret(label: String, value: String, onSubmit: (() -> Unit)? = null, onChange: (String) -> Unit) =
    Input(value, onChange, Modifier.fillMaxWidth(), label = label, secret = true, onSubmit = onSubmit)

private fun JsonObject.chatgpt() = str("provider") == "openai" && str("kind") == "token"

/** When the first of a limited key's models is free again. */
internal fun limitedUntil(key: JsonObject): String? = key.rows("limits").firstOrNull()?.str("until")

/** [place]: where a call tries the key among its provider's usable ones, 0 first; null when it is not tried. */
fun keyLook(key: JsonObject, place: Int?): Look {
    val state = key.str("state").orEmpty()
    return when {
        state == "signing in" -> Means.Owner.look("Waiting")
        state == "limited" -> Means.Owner.look("Limited until ${atWhen(limitedUntil(key).orEmpty())}")
        state.startsWith("broken") -> Means.Failed.look("Refused")
        state == "missing value" -> Means.Rest.look(if (key.chatgpt()) "Not signed in" else "No value")
        else -> Means.Live.look(place?.let(::orderWord) ?: "Ready", quiet = true)
    }
}

/** A place in a list tried from the top: what is set, not what ran. */
internal fun orderWord(place: Int): String = if (place == 0) "First choice" else "Fallback $place"

/** What an open key says of itself: each model at its limit, and when the key last served a call. */
fun keyNotes(key: JsonObject): List<String> =
    key.rows("limits").map { "${it.str("model")} is limited until ${atWhen(it.str("until").orEmpty())}" } +
        listOfNotNull(key.str("used_at")?.let { "Used last ${atWhen(it)}" })

/**
 * The keys by provider in pool order, and the usable ones' places. A key at a limit keeps its place: the limit is of
 * one model.
 */
internal fun byProvider(view: JsonObject): Pair<List<Pair<String, List<JsonObject>>>, Map<String?, Int>> {
    val groups =
        view
            .rows("keys")
            .groupBy { it.str("provider").orEmpty() }
            .toList()
            .sortedBy { KEY_PROVIDERS.indexOf(it.first).let { i -> if (i < 0) 99 else i } }
            .map { (p, ks) -> p to ks.sortedBy { it.str("priority")?.toIntOrNull() ?: 0 } }
    return groups to
        groups
            .flatMap { (_, ks) ->
                ks.filter { it.str("state") == "ok" || it.str("state") == "limited" }
                    .mapIndexed { i, k -> k.str("id") to i }
            }
            .toMap()
}

/**
 * The sign-in the dialog shows. [fresh]: of a key being added; [seen]: the view has listed it; [end]: why it ended
 * without a sign-in.
 */
private data class SignIn(
    val id: String,
    val label: String,
    val url: String,
    val code: String,
    val until: String,
    val fresh: Boolean,
    val seen: Boolean = false,
    val end: String? = null,
)

/** How sign-in [id] stands in the models view; one that was [seen] and is no longer listed is "gone". */
fun signInState(view: JsonObject?, id: String, seen: Boolean): String =
    view?.rows("sign_ins").orEmpty().firstOrNull { it.str("id") == id }?.str("state") ?: if (seen) "gone" else "waiting"

/** The keys a provider is limiting now. */
internal fun limitedKeys(view: JsonObject?): List<JsonObject> =
    view?.rows("keys").orEmpty().filter { it.str("state") == "limited" }

// --- Accounts and keys

/** What each provider's keys are for, beside its name. */
private val KEY_USES =
    mapOf(
        "anthropic" to "Agents, memory",
        "openai" to "Agents",
        "google" to "Agents, web search",
        "elevenlabs" to "Speech synthesis",
        "azure" to "Hearing",
    )

@Composable
internal fun KeysPage(client: UiClient, view: JsonObject?, v: SettingValues) {
    val ops = rememberOps(client)
    var adding by remember { mutableStateOf(false) }
    var open by remember { mutableStateOf<String?>(null) } // the id of the key whose details show under its row
    var signIn by remember { mutableStateOf<SignIn?>(null) }
    LaunchedEffect(view, signIn) { // the dialog follows its own sign-in, not the key's row
        val s = signIn ?: return@LaunchedEffect
        if (s.end != null) return@LaunchedEffect
        when (signInState(view, s.id, s.seen)) {
            "waiting" -> if (view?.rows("sign_ins").orEmpty().any { it.str("id") == s.id }) signIn = s.copy(seen = true)
            "expired" -> signIn = s.copy(until = "") // whatever this device's clock says
            "done" -> {
                signIn = null
                Toast.show("Signed in to ChatGPT")
            }
            "cancelled" -> signIn = null
            "gone" -> signIn = s.copy(end = "This sign-in ended: another one was started, or Clark restarted")
            else -> signIn = s.copy(end = "The sign-in failed; nothing was changed")
        }
    }
    fun started(label: String, fresh: Boolean) = { d: JsonObject ->
        ops.problem = null
        signIn =
            SignIn(
                d.str("id").orEmpty(),
                label,
                d.str("url").orEmpty(),
                d.str("code").orEmpty(),
                d.str("until").orEmpty(),
                fresh,
            )
    }
    LaunchedEffect(adding) { ops.problem = null } // the dialog opens, or closes, without the last one's refusal
    PageFrame(
        SettingsPage.Keys,
        (ops.problem ?: v.ops.problem).takeIf { !adding && signIn == null },
        { m ->
            Btn("Add key", { adding = true }, m, Kind.Primary, I.plus, enabled = view != null)
        },
    ) {
        Loaded(view, client, "models", skeleton = { KeyRows() }) { shown ->
            val (groups, places) = byProvider(shown)
            if (groups.isEmpty())
                Notice(I.key, "No keys yet", "Add a key so Agents can call a model.", action = "Add key") {
                    adding = true
                }
            for ((p, ks) in groups) key(p) {
                Part(providerName(p), KEY_USES[p]) {
                    SortRows(
                        ops,
                        ks,
                        { it.str("id").orEmpty() },
                        { it.str("label").orEmpty() },
                        keyRowHeight(),
                        move = { k, to, _ ->
                            "key.move" to args("provider" to p, "label" to k.str("label"), "position" to to + 1)
                        },
                        onGrab = { open = null },
                        head = if (stacked()) 56.dp else null,
                        more = { k ->
                            AnimatedVisibility(
                                open == k.str("id"),
                                enter = fadeIn(Motion.spec(Motion.PAGE)) + expandVertically(Motion.spec(Motion.PAGE)),
                                exit = fadeOut(Motion.spec(Motion.PAGE)) + shrinkVertically(Motion.spec(Motion.PAGE)),
                            ) {
                                KeyDetails(ops, k, { open = null }, started(k.str("label").orEmpty(), false))
                            }
                        },
                    ) { k ->
                        KeyRow(k, keyLook(k, places[k.str("id")]), open == k.str("id")) {
                            open = if (open == k.str("id")) null else k.str("id")
                        }
                    }
                }
            }
        }
        Part("Web search") {
            SettingRow("Model that searches the web", "Uses the Google key", first = true) {
                SavedField("Model that searches the web", v.text("web.search_model"), Modifier.width(wideControl())) {
                    text,
                    refused ->
                    v.save("web.search_model", JsonPrimitive(text), refused)
                }
            }
        }
    }
    if (adding)
        AddKeyDialog(ops, { adding = false }) { label, data ->
            adding = false
            started(label, true)(data)
        }
    signIn?.let { s ->
        val ref = args("provider" to "openai", "label" to s.label)
        SignInDialog(
            s.url,
            s.code,
            s.until,
            s.end,
            ops.problem,
            ops.busy,
            onRenew = { // a key being added has no row any more once its sign-in ended
                if (s.fresh) ops.run("key.add", JsonObject(ref + args("token" to true)), then = started(s.label, true))
                else ops.run("key.replace", ref, then = started(s.label, false))
            },
        ) {
            // closed when Clark answered; without a connection the page then says that it was not cancelled
            if (s.end != null) signIn = null
            else ops.run("key.sign_in_cancel", args("id" to s.id)).invokeOnCompletion { signIn = null }
        }
    }
}

/** On the phone and in a narrow card the meters stand under the name. */
@Composable internal fun keyRowHeight(): Dp = if (stacked()) 90.dp else 56.dp

/**
 * A key's row after its grip: the name over the hint, its three meters, the state; a press opens its details in place.
 */
@Composable
private fun RowScope.KeyRow(k: JsonObject, look: Look, open: Boolean, onClick: () -> Unit) {
    val limited = k.str("state") == "limited" // no room for the time beside the word: it takes the hint's line
    val models = k.rows("limits").mapNotNull { it.str("model") }
    val hint =
        (if (limited) listOf("until ${atWhen(limitedUntil(k).orEmpty())}") + models
            else listOfNotNull(k.str("hint"), k.str("region")))
            .joinToString(" · ")
    val stacked = stacked()
    val name: @Composable (Modifier) -> Unit = { m ->
        Column(m, verticalArrangement = Arrangement.spacedBy(Space.s2)) {
            Text(
                k.str("label").orEmpty(),
                style = rowText(),
                color = C.fg,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (hint.isNotEmpty())
                Text(
                    hint,
                    style = if (limited) T.meta else T.monoSm,
                    color = C.fg3,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
        }
    }
    val end: @Composable () -> Unit = {
        RowState(if (limited) look.copy(word = "Limited") else look, if (stacked) Modifier else Modifier.width(100.dp))
        val turn by animateFloatAsState(if (open) -90f else 90f, Motion.spec(Motion.PAGE))
        Icon(I.chevronRight, 12.dp, C.fg4, Modifier.rotate(turn))
    }
    val row =
        Modifier.weight(1f).pressRow(onClick, RoundedCornerShape(Radius.md)).semantics {
            stateDescription = if (open) "Open" else "Closed"
        }
    if (stacked)
        Column(row.padding(vertical = Space.s12), verticalArrangement = Arrangement.spacedBy(Space.s10)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                name(Modifier.weight(1f))
                end()
            }
            KeyMeters(k)
        }
    else
        Row(
            row.heightIn(min = 52.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s16),
        ) {
            name(Modifier.weight(1f))
            KeyMeters(k, Modifier.width(264.dp))
            end()
        }
}

/** The dot and word at a row's right. */
@Composable
private fun RowState(look: Look, modifier: Modifier = Modifier) =
    Row(modifier, Arrangement.spacedBy(Space.s6, Alignment.End), Alignment.CenterVertically) {
        Dot(look.dot)
        Text(look.word, style = T.bodySm, color = look.color, maxLines = 1)
    }

/** Under an open key: its use or its budgets, a new sign-in for a ChatGPT key, and its removal. */
@Composable
private fun KeyDetails(ops: OpRunner, k: JsonObject, close: () -> Unit, onSignIn: (JsonObject) -> Unit) {
    val ref = args("provider" to k.str("provider"), "label" to k.str("label"))
    var sure by remember { mutableStateOf(false) } // Remove asks once more: the value cannot be read back
    Column(
        Modifier.fillMaxWidth().padding(start = if (stacked()) 0.dp else 49.dp, top = Space.s4, bottom = Space.s14),
        verticalArrangement = Arrangement.spacedBy(Space.s10),
    ) {
        KeyUsage(ops, k)
        for (line in keyNotes(k)) Text(line, style = T.meta, color = C.fg3)
        Row(
            Modifier.fillMaxWidth().hairline().padding(top = Space.s10),
            Arrangement.spacedBy(Space.s8),
            Alignment.CenterVertically,
        ) {
            if (k.chatgpt()) Btn("Sign in again", { ops.run("key.replace", ref, then = onSignIn) }, enabled = !ops.busy)
            Btn(
                if (sure) "Remove for good" else "Remove",
                {
                    if (!sure) sure = true
                    else
                        ops.run("key.rm", ref, toast = "Key removed") { d ->
                            close()
                            d.str("left_behind")?.let {
                                Toast.show("Removed. Its sign-in folder is deleted once Clark stops: $it")
                            }
                        }
                },
                if (k.chatgpt()) Modifier else Modifier.flushStart(),
                Kind.QuietDanger,
                enabled = !ops.busy,
            )
        }
    }
}

@Composable
@OptIn(ExperimentalLayoutApi::class)
private fun AddKeyDialog(ops: OpRunner, onDismiss: () -> Unit, onSignIn: (String, JsonObject) -> Unit) {
    var provider by remember { mutableStateOf(KEY_PROVIDERS.first()) }
    var label by remember { mutableStateOf("") }
    var token by remember { mutableStateOf(false) }
    var region by remember { mutableStateOf("") }
    var value by remember { mutableStateOf("") }
    val chatgpt = provider == "openai" && token
    val ready = label.isNotBlank() && (chatgpt || value.isNotEmpty()) && !ops.busy
    val add = {
        if (ready) {
            val base =
                args(
                    "provider" to provider,
                    "label" to label.trim(),
                    "token" to token,
                    "region" to region.trim().ifEmpty { null }.takeIf { provider == "azure" },
                )
            if (chatgpt) ops.run("key.add", base) { onSignIn(label.trim(), it) }
            else
                ops.secret(value)?.let { s ->
                    ops.run("key.add", JsonObject(base + args("value" to s)), toast = "Added") { onDismiss() }
                }
        }
    }
    Dialog(
        "Add key",
        onDismiss,
        460.dp,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn(
                if (ops.busy) "Adding…" else if (chatgpt) "Sign in" else "Add",
                { add() },
                kind = Kind.Primary,
                enabled = ready,
            )
        },
    ) {
        Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
            Text("Provider", style = T.meta, color = C.fg3)
            FlowRow(horizontalArrangement = Arrangement.spacedBy(Space.s2)) {
                for (p in KEY_PROVIDERS) SegItem(providerName(p), p == provider) {
                    provider = p
                    token = false
                }
            }
        }
        Input(
            label,
            { label = it },
            Modifier.fillMaxWidth(),
            label = "Name",
            placeholder = "Personal",
            onSubmit = { add() },
        )
        if (provider == "anthropic" || provider == "openai")
            Column(verticalArrangement = Arrangement.spacedBy(Space.s6)) {
                Text("Kind", style = T.meta, color = C.fg3)
                Segmented(
                    listOf("API key", if (provider == "openai") "ChatGPT sign-in" else "Subscription token"),
                    if (token) 1 else 0,
                    { token = it == 1 },
                )
            }
        if (provider == "azure")
            Input(
                region,
                { region = it },
                Modifier.fillMaxWidth(),
                label = "Region",
                placeholder = "koreacentral",
                onSubmit = { add() },
            )
        if (chatgpt) DialogText("Clark shows a code to enter on the ChatGPT sign-in page.")
        else {
            Secret(if (token) "Token" else "Key", value, { add() }) { value = it }
            SealedNote()
        }
        ProblemLine(ops.problem)
    }
}

/**
 * Board W-61: the device code, its page, and the wait to the time [until] at which Clark drops the code; [end]: why it
 * is over.
 */
@Composable
fun SignInDialog(
    url: String,
    code: String,
    until: String,
    end: String? = null,
    problem: String? = null,
    busy: Boolean = false,
    onRenew: () -> Unit = {},
    onCancel: () -> Unit,
) {
    ticking()
    val left = -(secondsSince(until) ?: 0L).coerceAtMost(0L)
    val over = end != null || left == 0L
    val clipboard = LocalClipboardManager.current
    val uri = LocalUriHandler.current
    Dialog(
        "Sign in to ChatGPT",
        onCancel,
        460.dp,
        buttons = {
            Btn(if (end != null) "Close" else "Cancel", onCancel, enabled = !busy)
            if (over) Btn("Get a new code", onRenew, kind = Kind.Primary, enabled = !busy)
        },
    ) {
        if (!over) { // a code that is over helps nobody
            DialogText(
                "Open the page on any device, sign in with the ChatGPT account and enter this code. Clark waits here."
            )
            Column(
                Modifier.fillMaxWidth()
                    .background(C.field, RoundedCornerShape(Radius.x2))
                    .border(1.dp, C.tint3, RoundedCornerShape(Radius.x2))
                    .padding(Space.s14),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                Text(
                    code,
                    style = T.mono.copy(fontSize = 28.sp, lineHeight = 34.sp, letterSpacing = 0.18.em),
                    color = C.fg,
                )
                Text(url.removePrefix("https://"), style = T.bodySm, color = C.fg3)
                Row(horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                    Btn("Copy code", { clipboard.setText(AnnotatedString(code)) }, icon = I.copy)
                    Btn("Open page", { runCatching { uri.openUri(url) } }, icon = I.connections)
                }
            }
        }
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
            if (!over) Spinner()
            else Icon(if (end != null) I.warning else I.clock, 14.dp, if (end != null) C.dangerFg else C.fg3)
            Text(
                end
                    ?: if (over) "The code has expired"
                    else
                        "Waiting for the sign-in · code expires in ${left / 60}:${(left % 60).toString().padStart(2, '0')}",
                style = T.bodySm,
                color = if (end != null) C.dangerFg else C.fg3,
            )
        }
        ProblemLine(problem)
    }
}

// --- Local models and compute

private val USE_NAMES =
    mapOf(
        "embed.index" to "Embedding, indexing",
        "embed.query" to "Embedding, search",
        "rerank" to "Reranking",
        "llm" to "Local LLM",
        "stt" to "Speech recognition",
        "tts" to "Speech synthesis",
    )

private val USE_HELP =
    mapOf(
        "llm" to "Agents set to a local model",
        "embed.index" to "When new memories are stored",
        "embed.query" to "When memories are searched",
        "rerank" to "Orders the search results",
    )

/** The models setup installs, by purpose (`built_in` of the view): the title, what it does, and its compute uses. */
private class Purpose(val label: String, val about: String, val glyph: Glyph, vararg val uses: String)

private val PURPOSES =
    mapOf(
        "embed" to Purpose("Embedding", "Memory search", I.search, "embed.index", "embed.query"),
        "rerank" to Purpose("Reranking", "Memory search", I.tasks, "rerank"),
        "stt" to Purpose("Speech recognition", "Local entry on Voice", I.mic, "stt"),
        "tts" to Purpose("Speech synthesis", "Local entry on Voice", I.speak, "tts"),
    )

/** Why [use] runs on the CPU although another device is chosen; null when it runs on its own. */
private fun cpuInstead(compute: JsonObject, use: String): String? =
    compute.obj("cpu_instead")?.str(use)?.let { why ->
        val id = compute.obj("current")?.str(use)
        "Runs on the CPU: ${compute.rows("devices").firstOrNull { it.str("id") == id }?.str("name") ?: id} $why"
    }

/** One model on the Main PC: what it is for, its name, size and state. */
@Composable
private fun ModelLine(
    icon: Glyph,
    title: String,
    sub: String,
    warn: String?,
    state: Look,
    first: Boolean,
    action: (@Composable () -> Unit)? = null,
) =
    Row(
        Modifier.fillMaxWidth().hairline(!first).heightIn(min = 52.dp).padding(vertical = Space.s8),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s14),
    ) {
        Icon(icon, 16.dp, C.fg3)
        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(1.dp)) {
            Text(title, style = rowText(), color = C.fg, maxLines = 1, overflow = TextOverflow.Ellipsis)
            Text(sub, style = T.meta, color = C.fg3, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (warn != null) Text(warn, style = T.meta, color = C.warn)
        }
        RowState(state)
        action?.invoke()
    }

@Composable
internal fun LocalPage(client: UiClient, view: JsonObject?) {
    val ops = rememberOps(client)
    val adder = rememberOps(client) // its own: a download must not hold the hardware choices
    var source by remember { mutableStateOf("") }
    var removing by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(removing) { ops.problem = null } // the dialog opens, or closes, without the last one's refusal
    val add = {
        if (source.isNotBlank() && !adder.busy)
            adder.run("model.add", args("source" to source.trim())) { d ->
                source = ""
                Toast.show(
                    if (d.flag("runtime_running")) "Added"
                    else "Added. The local model runtime is not running, so nothing can use it yet."
                )
            }
    }
    val phone = isPhone()
    PageFrame(SettingsPage.Local, (ops.problem ?: adder.problem).takeIf { removing == null }) {
        Loaded(view, client, "models", skeleton = { LocalRows() }) { v ->
            val models = v.rows("models")
            val compute = v.obj("compute") ?: EMPTY
            val devices = compute.rows("devices")
            val current = compute.obj("current") ?: EMPTY
            val builtIn = v.rows("built_in")
            if (builtIn.isNotEmpty())
                Part("Memory and speech", size(builtIn.sumOf { it.long("bytes") ?: 0 })) {
                    builtIn.forEachIndexed { i, m ->
                        val p = PURPOSES[m.str("use")] ?: return@forEachIndexed
                        val bytes = m.long("bytes")
                        ModelLine(
                            p.glyph,
                            p.label,
                            listOfNotNull(m.str("name"), bytes?.let(::size), p.about).joinToString(" · "),
                            p.uses.firstNotNullOfOrNull { cpuInstead(compute, it) },
                            if (bytes != null) Means.Live.look("Installed", quiet = true)
                            else Means.Rest.look("Not installed"),
                            i == 0,
                        )
                    }
                }
            Part(
                "Local LLM",
                if (models.isEmpty()) null
                else "${plural(models.size, "model")}, ${size(models.sumOf { it.long("bytes") ?: 0 })}",
            ) {
                if (models.isEmpty())
                    Text(
                        "None installed. Agents use the model accounts. Add a model file or URL under Advanced.",
                        style = T.bodySm,
                        color = C.fg3,
                        modifier = Modifier.padding(vertical = Space.s10),
                    )
                val warn = cpuInstead(compute, "llm")
                if (models.isNotEmpty() && (warn != null || !v.flag("runtime")))
                    Box(Modifier.padding(top = Space.s6, bottom = Space.s8)) {
                        NoteLine(warn ?: "The local model runtime is not running, so no Agent can use these now.")
                    }
                models.forEachIndexed { i, model ->
                    val name = model.str("name").orEmpty()
                    val users = strings(model, "used_by")
                    ModelLine(
                        I.reasoning,
                        name,
                        size(model.long("bytes") ?: 0) +
                            if (users.isEmpty()) "" else " · Used by ${users.joinToString(transform = ::seriesName)}",
                        null,
                        if (!v.flag("runtime")) Means.Rest.look("Off")
                        else Means.Live.look(if (model.flag("loaded")) "Loaded" else "Ready", quiet = true),
                        i == 0,
                    ) {
                        Btn("Remove", { removing = name })
                    }
                }
            }
            PageFold("Advanced: add a model file or URL") {
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(Space.s8),
                ) {
                    LineField(
                        "Path on the Main PC or a URL",
                        source,
                        { source = it },
                        Modifier.weight(1f),
                        placeholder = "Path on the Main PC or a URL",
                        onEnter = { add() },
                    )
                    Btn(if (adder.busy) "Adding…" else "Add", { add() }, enabled = !adder.busy && source.isNotBlank())
                }
            }
            PageFold("Advanced: compute device for each purpose") {
                USE_NAMES.keys
                    .filter { it in strings(compute, "uses") }
                    .forEachIndexed { i, u ->
                        key(u) {
                            var choosing by remember {
                                mutableStateOf<String?>(null)
                            } // until Clark answers: for language models it installs first
                            val able =
                                devices
                                    .filter { u in strings(it, "uses") || it.str("id") == current.str(u) }
                                    .map { it.str("id").orEmpty() to it.str("name").orEmpty() }
                            // the chosen device cannot do it now: Clark falls back to the CPU, and says why
                            val why = cpuInstead(compute, u)
                            SettingRow(
                                USE_NAMES.getValue(u),
                                if (choosing != null && u == "llm") "Installing what it needs on the Main PC…"
                                else why ?: USE_HELP[u],
                                i == 0,
                                helpColor = if (why != null && choosing == null) C.warn else C.fg3,
                            ) {
                                SelectField(
                                    choosing ?: current.str(u).orEmpty(),
                                    able,
                                    {
                                        if (it != current.str(u) && choosing == null) {
                                            choosing = it
                                            ops.run(
                                                    "compute.set",
                                                    args("use" to u, "device" to it),
                                                    toast = "Saved",
                                                    inOrder = true,
                                                )
                                                .invokeOnCompletion { choosing = null }
                                        }
                                    },
                                    Modifier.width(wideControl()).semanticsLabel("Run ${USE_NAMES[u]} on"),
                                    placeholder = if (able.isEmpty()) "Nothing can run it" else "Not set",
                                    fit = true,
                                )
                            }
                        }
                    }
            }
        }
    }
    removing?.let { name ->
        val users =
            view
                ?.rows("models")
                .orEmpty()
                .firstOrNull { it.str("name") == name }
                ?.let { strings(it, "used_by") }
                .orEmpty()
        Dialog(
            "Remove $name?",
            { removing = null },
            buttons = {
                Btn("Cancel", { removing = null })
                Btn(
                    if (ops.busy) "Removing…" else "Remove model",
                    { ops.run("model.rm", args("name" to name), toast = "Model removed") { removing = null } },
                    kind = Kind.Danger,
                    enabled = !ops.busy && users.isEmpty(),
                )
            },
        ) {
            DialogText(
                if (users.isEmpty()) "The model file is deleted from the Main PC. Nothing uses it now."
                else
                    "Used by ${users.joinToString { if (it == "Memory") it else "the Agent $it" }}. Choose another model there first, then it can be removed."
            )
            ProblemLine(ops.problem)
        }
    }
}

// --- Voice

private val VOICE_PROVIDERS = listOf("elevenlabs", "azure", "local", "system")
private val VOICE_NAMES =
    mapOf("elevenlabs" to "ElevenLabs", "azure" to "Azure", "local" to "Local", "system" to "Built-in speech")
private val STAGES =
    listOf(
        "final" to "Final transcript",
        "core_signalled" to "Clark Core starts",
        "first_sentence" to "First sentence",
        "first_audio_sent" to "First audio sent",
        "first_sound" to "First sound",
    )

// What an entry's provider reads: a model only ElevenLabs (the others have one), a voice every provider that speaks.
private fun readsModel(provider: String?) = provider == "elevenlabs"

private fun readsVoice(kind: String) = kind == "tts"

private fun listsVoices(provider: String?) = provider != "system"

/** "ElevenLabs eleven_flash_v2_5", "Local". */
fun voiceName(e: JsonObject): String =
    listOfNotNull(voiceProvider(e), e.str("model").takeIf { readsModel(e.str("provider")) }).joinToString(" ")

/** The provider of a voice entry as the Settings list names it. */
internal fun voiceProvider(e: JsonObject): String = VOICE_NAMES[e.str("provider")] ?: e.str("provider").orEmpty()

/**
 * A voice entry's line. [voices]: the answer of `voice.voices` for its provider, which names the voice; its id until
 * then.
 */
fun voiceSub(e: JsonObject, kind: String, voices: JsonObject? = null): String {
    val where =
        when (e.str("provider")) {
            "local" -> "Main PC"
            "system" -> "Windows or Android, on each device"
            else -> "Cloud"
        }
    return where + (e.str("voice")?.takeIf { readsVoice(kind) }?.let { " · voice ${voiceLabel(voices, it)}" } ?: "")
}

private fun voiceLabel(voices: JsonObject?, id: String): String =
    voices?.rows("voices")?.firstOrNull { it.str("id") == id }?.str("name") ?: id

/** What a voice select offers: the provider's own choice first (an empty id), then every voice by name. */
fun voiceChoices(voices: JsonObject?): List<Pair<String, String>> {
    val own =
        voices?.str("default")?.let { id -> voices.rows("voices").firstOrNull { it.str("id") == id }?.str("name") }
    return listOf("" to if (own == null) "Default" else "Default ($own)") +
        voices?.rows("voices").orEmpty().map { it.str("id").orEmpty() to it.str("name").orEmpty() }
}

/** The voices of each provider as `voice.voices` gave them, and why one did not come. */
private class VoiceLists(private val client: UiClient) {
    val lists = mutableStateMapOf<String, JsonObject>()
    val problems = mutableStateMapOf<String, String>()

    suspend fun load(provider: String?) {
        if (provider == null || !listsVoices(provider) || provider in lists) return
        problems -= provider
        val answer = client.call("voice.voices", args("provider" to provider))
        val data = answer.data
        if (answer.ok && data != null) lists[provider] = data
        else problems[provider] = answer.message ?: "The voices did not load."
    }
}

/** The voice of [provider], picked from its list; Built-in speech, whose voices are each device's own, is typed. */
@Composable
private fun VoiceSelect(voices: VoiceLists, provider: String, value: String, on: Boolean, onPick: (String) -> Unit) {
    LaunchedEffect(provider, on) { if (on) voices.load(provider) }
    val list = voices.lists[provider]
    val problem = voices.problems[provider]
    SelectField(
        value,
        voiceChoices(list),
        onPick,
        Modifier.fillMaxWidth(),
        label = if (list == null && problem == null) "Voice (loading…)" else "Voice",
        fit = true,
    )
    ProblemLine(problem)
}

/** [e] speaking with voice [id]; an empty id leaves the choice to its provider. */
fun withVoice(e: JsonObject, id: String): JsonObject =
    JsonObject(if (id.isEmpty()) e - "voice" else e + ("voice" to JsonPrimitive(id)))

/**
 * A voice entry's place, or that no key of its provider can serve it. What runs on the Main PC or the device itself has
 * no key to judge by.
 */
fun voiceLook(e: JsonObject, place: Int, keys: List<JsonObject>?): Look {
    val provider = e.str("provider")
    if (provider == "local" || provider == "system" || keys == null) return Means.Rest.look(orderWord(place))
    val usable = keys.any {
        it.str("provider") == provider && (it.str("state") == "ok" || it.str("state") == "limited")
    }
    return if (usable) Means.Live.look(orderWord(place), quiet = true) else Means.Owner.look("No key")
}

@Composable
internal fun VoicePage(client: UiClient, view: JsonObject?) {
    val ops = rememberOps(client)
    val reader = rememberOps(client)
    var stats by remember { mutableStateOf<JsonObject?>(null) }
    var open by remember {
        mutableStateOf<Pair<String, JsonObject>?>(null)
    } // the entry, not its place: another device may reorder
    var adding by remember { mutableStateOf<String?>(null) }
    val on = connected(client)
    val voices = remember { VoiceLists(client) }
    val speaking =
        view?.obj("voice")?.rows("tts").orEmpty().filter { it.str("voice") != null }.mapNotNull { it.str("provider") }
    LaunchedEffect(on, speaking) { if (on) for (p in speaking) launch { voices.load(p) } } // the rows name their voices
    fun loadStats() = reader.run("voice.stats") { stats = it }
    LaunchedEffect(on) { if (on) loadStats() }
    LaunchedEffect(open, adding) { ops.problem = null } // a dialog opens, or closes, without the last one's refusal
    val phone = isPhone()
    PageFrame(SettingsPage.Voice, ops.problem.takeIf { open == null && adding == null }) {
        Loaded(view, client, "models", skeleton = { VoiceRows() }) { v ->
            val voice = v.obj("voice") ?: EMPTY
            fun save(kind: String, entries: List<JsonObject>, toast: String) {
                if (!ops.busy)
                    ops.run("voice.edit", args(kind to JsonArray(entries)), toast = toast) {
                        open = null
                        adding = null
                    }
            }
            @Composable
            fun VoiceList(kind: String, title: String, m: Modifier) {
                val entries = voice.rows(kind)
                val free = VOICE_PROVIDERS.any { p -> entries.none { it.str("provider") == p } }
                Part(
                    title,
                    modifier = m,
                    action = if (!free) null else ({ Btn("Add", { adding = kind }, icon = I.plus) }),
                ) {
                    SortRows(
                        ops,
                        entries,
                        { it.str("provider").orEmpty() },
                        ::voiceName,
                        if (phone) 54.dp else 52.dp,
                        move = { _, _, order -> "voice.edit" to args(kind to JsonArray(order)) },
                    ) { e ->
                        Row(
                            Modifier.weight(1f)
                                .pressRow({ open = kind to e }, RoundedCornerShape(Radius.md))
                                .heightIn(min = if (phone) 52.dp else 48.dp),
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(Space.s12),
                        ) {
                            Column(Modifier.weight(1f)) {
                                Text(
                                    voiceName(e),
                                    style = rowText(),
                                    color = C.fg,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                                Text(
                                    voiceSub(e, kind, voices.lists[e.str("provider")]),
                                    style = T.meta,
                                    color = C.fg3,
                                    maxLines = 1,
                                    overflow = TextOverflow.Ellipsis,
                                )
                            }
                            RowState(voiceLook(e, entries.indexOf(e), view?.rows("keys")))
                        }
                    }
                }
            }
            if (phone) {
                VoiceList("stt", "Speech recognition", Modifier)
                VoiceList("tts", "Speech synthesis", Modifier)
            } else
                Row(horizontalArrangement = Arrangement.spacedBy(Space.s40)) {
                    VoiceList("stt", "Speech recognition", Modifier.weight(1f))
                    VoiceList("tts", "Speech synthesis", Modifier.weight(1f))
                }
            open?.let { (kind, e) ->
                val entries = voice.rows(kind)
                if (e !in entries) {
                    LaunchedEffect(e) { open = null }
                    return@let
                } // removed or changed on another device meanwhile
                Dialog(
                    voiceName(e),
                    { open = null },
                    buttons = {
                        Btn(
                            "Remove",
                            { save(kind, entries - e, "Removed") },
                            kind = Kind.Danger,
                            enabled = entries.size > 1 && !ops.busy,
                        )
                        Spacer(Modifier.weight(1f))
                        Btn("Close", { open = null })
                    },
                ) {
                    Facts(
                        listOfNotNull(
                            "Provider" to voiceProvider(e),
                            e.str("model")?.takeIf { readsModel(e.str("provider")) }?.let { "Model" to it },
                            e.str("voice")
                                ?.takeIf { readsVoice(kind) && !listsVoices(e.str("provider")) }
                                ?.let { "Voice" to it },
                            stats?.obj("used")?.obj(kind)?.str(e.str("provider").orEmpty())?.let {
                                "Used last" to dayAndTime(it)
                            },
                        )
                    )
                    val provider = e.str("provider").orEmpty()
                    if (readsVoice(kind) && listsVoices(provider))
                        VoiceSelect(voices, provider, e.str("voice").orEmpty(), on) { id ->
                            if (id != e.str("voice").orEmpty())
                                save(kind, entries.map { if (it == e) withVoice(e, id) else it }, "Saved")
                        }
                    if (entries.size == 1) DialogText("This is the only one. Add another before you remove it.")
                    ProblemLine(ops.problem)
                }
            }
            adding?.let { kind ->
                AddVoiceDialog(ops, voices, on, kind, voice.rows(kind), { adding = null }) {
                    save(kind, voice.rows(kind) + it, "Added")
                }
            }
        }
        PageFold("Latency") { Timing(stats, reader.problem.takeIf { stats == null && !reader.busy }, ::loadStats) }
    }
}

/** Where a turn's time goes: each stage's bar runs from the stage before it to its own time. */
@Composable
private fun Timing(stats: JsonObject?, problem: String?, retry: () -> Unit) = Column {
    if (stats == null)
        return@Column if (problem != null) LoadProblem("The latency", problem, retry = retry)
        else rememberBones().TimingLines()
    if (stats.int("turns") == 0) return@Column Text("No voice turns yet.", style = T.meta, color = C.fg3)
    Text(
        "Time after the end of your speech, median of ${plural(stats.int("turns"), "voice turn")}",
        style = T.meta,
        color = C.fg3,
        modifier = Modifier.padding(bottom = Space.s8),
    )
    val ms = STAGES.map { (k, _) -> stats.obj("stages")?.obj(k)?.num("median")?.toFloat() }
    val top = ms.maxOf { it ?: 0f }.coerceAtLeast(1f)
    STAGES.forEachIndexed { i, (_, label) ->
        val at = ms[i]
        val from = (ms.take(i).lastOrNull { it != null } ?: 0f).coerceAtMost(at ?: 0f)
        Row(
            Modifier.fillMaxWidth().height(28.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s12),
        ) {
            Text(
                label,
                style = T.bodySm,
                color = C.fg,
                maxLines = 1,
                modifier = Modifier.width(if (isPhone()) 104.dp else 120.dp),
            )
            Canvas(Modifier.weight(1f).height(6.dp)) {
                val round = CornerRadius(size.height / 2)
                drawRoundRect(C.tint2, cornerRadius = round)
                if (at != null)
                    drawRoundRect(
                        C.fg,
                        Offset(size.width * from / top, 0f),
                        Size((size.width * (at - from) / top).coerceAtLeast(size.height), size.height),
                        round,
                    )
            }
            Text(
                at?.let { "${seconds(it.toLong())} sec" } ?: "—",
                style = T.bodySm.num,
                color = C.fg3,
                textAlign = TextAlign.End,
                maxLines = 1,
                modifier = Modifier.width(62.dp),
            )
        }
    }
}

/** Milliseconds as seconds with two decimals: 1180 -> "1.18". */
fun seconds(ms: Long): String = "${(ms + 5) / 1000}.${((ms + 5) % 1000 / 10).toString().padStart(2, '0')}"

@Composable
@OptIn(ExperimentalLayoutApi::class)
private fun AddVoiceDialog(
    ops: OpRunner,
    voices: VoiceLists,
    on: Boolean,
    kind: String,
    present: List<JsonObject>,
    onDismiss: () -> Unit,
    onAdd: (JsonObject) -> Unit,
) {
    val free = VOICE_PROVIDERS.filter { p -> present.none { it.str("provider") == p } }
    var provider by remember { mutableStateOf(free.firstOrNull()) }
    var model by remember { mutableStateOf("") }
    var voice by remember { mutableStateOf("") }
    val ready = provider in free && !ops.busy // another device may have added it meanwhile
    val add = {
        if (ready)
            onAdd(
                args(
                    "provider" to provider,
                    "model" to model.trim().ifEmpty { null }.takeIf { readsModel(provider) },
                    "voice" to voice.trim().ifEmpty { null }.takeIf { readsVoice(kind) },
                )
            )
    }
    Dialog(
        "Add a voice provider",
        onDismiss,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn(if (ops.busy) "Adding…" else "Add", { add() }, kind = Kind.Primary, enabled = ready)
        },
    ) {
        FlowRow(horizontalArrangement = Arrangement.spacedBy(Space.s2)) {
            for (p in free) SegItem(VOICE_NAMES.getValue(p), p == provider) {
                provider = p
                voice = ""
            }
        }
        if (readsModel(provider))
            Input(
                model,
                { model = it },
                Modifier.fillMaxWidth(),
                label = "Model (empty: the provider's default)",
                last = true,
                onSubmit = { add() },
            )
        val p = provider
        if (readsVoice(kind) && p != null && listsVoices(p)) VoiceSelect(voices, p, voice, on) { voice = it }
        else if (readsVoice(kind))
            Input(
                voice,
                { voice = it },
                Modifier.fillMaxWidth(),
                label = "Voice (empty: the provider's default)",
                onSubmit = { add() },
            )
        ProblemLine(ops.problem)
    }
}
