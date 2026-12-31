package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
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
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.serialization.json.JsonObject

// The Model tab on both widths (boards d7, d8; D-FQ; E-22): each provider's own list, as Core last read it from the
// provider.

/** The models a card shows closed: the newest of each line, and the one in use wherever it stands. */
internal fun firstModels(p: JsonObject, inUse: String?): List<JsonObject> =
    p.rows("models").filter { it.flag("first") || it.str("id") == inUse }

/**
 * The model that takes over from one that is gone: the newest usable one of the same line, else of the same provider.
 */
internal fun successor(catalog: JsonObject?, provider: String?, gone: String?): JsonObject? {
    val p = catalog?.rows("providers")?.firstOrNull { it.str("provider") == provider } ?: return null
    val free = p.rows("models").filter { usable(p, it) }
    return free.firstOrNull { it.str("line") == lineOf(gone.orEmpty()) } ?: free.firstOrNull()
}

/** As Core's `catalog.line`: the id without its versions and dates. */
internal fun lineOf(id: String): String =
    id.split('-', '_').filter { it.isNotEmpty() && !it[0].isDigit() }.joinToString("-")

internal fun contextSize(n: Long?): String =
    when {
        n == null || n <= 0 -> ""
        n >= 1_000_000 -> "${n / 1_000_000}M"
        else -> "${n / 1000}K"
    }

@Composable
internal fun ModelBoard(
    client: UiClient,
    ops: OpRunner,
    lists: OpRunner,
    slug: String,
    a: JsonObject,
    onKeys: () -> Unit,
) {
    val catalog = watched(client, "catalog") { it }
    val saved = a.obj("model")
    val savedPair = saved?.let { it.str("provider").orEmpty() to it.str("model").orEmpty() }
    val draft = remember(slug) { Draft(savedPair) }
    LaunchedEffect(draft, savedPair) { draft.view(savedPair) }
    val inUse = draft.shown
    val name = a.str("name").orEmpty()
    val own = saved?.str("base_url")
    fun pick(provider: String, id: String) {
        ops.save(
            draft,
            provider to id,
            "agent.edit",
            args("slug" to slug, "values" to args("model" to args("provider" to provider, "model" to id))),
            toast = "Saved",
        )
    }
    val shownName = inUse?.let { listedName(catalog, "${it.first}/${it.second}") }
    val phone = isPhone()
    val likeClark =
        @Composable {
            val clark = watched(client, "agents") { it }?.let(::clarksModel).orEmpty()
            // A copy, not a link: Core has no "as Clark's" setting, and an Agent without a model does not run.
            if (
                !a.flag("human_channel") &&
                    clark in modelChoices(catalog).map { it.first } &&
                    clark != "${inUse?.first}/${inUse?.second}"
            )
                Btn(
                    "Use ${listedName(catalog, clark)}, as Clark does",
                    { pick(clark.substringBefore("/"), clark.substringAfter("/")) },
                    enabled = !ops.busy,
                )
        }
    Column(if (phone) Modifier else Modifier.fillMaxSize(), verticalArrangement = Arrangement.spacedBy(Space.s12)) {
        val gone = a.str("model_gone") != null
        val next = if (gone) successor(catalog, saved?.str("provider"), saved?.str("model")) else null
        if (gone)
            Strip(C.warn.copy(alpha = 0.35f)) {
                Column(Modifier.weight(1f)) {
                    Text(
                        "${savedPair?.let { listedName(catalog, "${it.first}/${it.second}") }} is no longer offered",
                        style = T.label.copy(fontSize = 14.sp),
                        color = C.warn,
                    )
                    Text(
                        "${agentProvider(saved?.str("provider"))} removed it from its list. $name’s tasks wait until you pick another model.",
                        style = T.bodySm,
                        color = C.fg3,
                    )
                }
                if (next != null)
                    Btn(
                        "Use ${next.str("name")}",
                        { pick(saved?.str("provider").orEmpty(), next.str("id").orEmpty()) },
                        kind = Kind.Primary,
                        enabled = !ops.busy,
                    )
            }
        else
            Strip {
                Column(Modifier.weight(1f)) {
                    Text("$name uses", style = T.meta, color = C.fg4)
                    Text(
                        if (inUse == null) "No model"
                        else if (own != null) "$shownName on $own" else shownName.orEmpty(),
                        style = T.headline,
                        color = C.fg,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                if (!isPhone()) Text("A change applies from the next task", style = T.meta, color = C.fg4)
                if (!phone) likeClark()
            }
        if (phone && !gone) likeClark() // under the name: beside it there is no room
        val providers = catalog?.rows("providers")
        if (providers == null) rememberBones().run { Panel(80.dp, Modifier.fillMaxWidth()) { Rows(6, 42.dp) } }
        else if (phone)
            for (p in providers) ProviderCard(
                lists,
                p,
                inUse?.takeIf { it.first == p.str("provider") && own == null }?.second,
                Modifier.fillMaxWidth(),
                onKeys,
            ) {
                pick(p.str("provider").orEmpty(), it)
            }
        else
            for (pair in providers.chunked(2)) Row(
                Modifier.weight(1f),
                horizontalArrangement = Arrangement.spacedBy(Space.s12),
            ) {
                for (p in pair) ProviderCard(
                    lists,
                    p,
                    inUse?.takeIf { it.first == p.str("provider") && own == null }?.second,
                    Modifier.weight(1f).fillMaxHeight(),
                    onKeys,
                ) {
                    pick(p.str("provider").orEmpty(), it)
                }
            }
    }
}

/** At the right of the tab bar: when the lists were read, and Refresh. */
@Composable
internal fun RowScope.ListsRead(
    client: UiClient,
    ops: OpRunner,
) { // [ops]: the lists' own runner, so a read greys no other button
    val at = watched(client, "catalog") { it }?.str("read_at")
    Text(
        if (at == null) "Updates by itself" else "Updates by itself, last ${shortWhen(at)}",
        style = T.meta,
        color = C.fg4,
    )
    Btn("Refresh", { ops.run("catalog.refresh") }, icon = I.retry, enabled = !ops.busy)
}

@Composable
private fun Strip(line: Color = C.tint3, content: @Composable RowScope.() -> Unit) {
    Row(
        Modifier.fillMaxWidth()
            .glass()
            .border(1.dp, line, RoundedCornerShape(Radius.card))
            .padding(horizontal = Space.s18, vertical = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s14),
        content = content,
    )
}

/** What a card says of its provider: the dot, the words and their colour. */
internal fun providerLook(p: JsonObject): Look =
    when (p.str("state")) {
        "ok" -> Look(C.fg4, p.str("key") ?: "Runtime running", C.fg4)
        "refused" -> Means.Failed.look("Key refused")
        "not_reached" -> Means.Owner.look("Not reached")
        "stopped" -> Means.Failed.look("Runtime not running")
        "reading" -> Means.Off.look("Reading the list")
        else -> Means.Off.look("No key")
    }

@Composable
private fun ProviderCard(
    ops: OpRunner,
    p: JsonObject,
    inUse: String?,
    modifier: Modifier,
    onKeys: () -> Unit,
    onPick: (String) -> Unit,
) {
    val phone = isPhone() // there the page scrolls, not the card
    val look = providerLook(p)
    val id = p.str("provider").orEmpty()
    val models = p.rows("models")
    var all by remember { mutableStateOf(false) }
    val shown = if (all || id == "local") models else firstModels(p, inUse)
    Section(
        agentProvider(id),
        modifier,
        fill = !phone,
        header = {
            Spacer(Modifier.weight(1f))
            Dot(look.dot)
            Text(look.word, style = T.meta, color = look.color, modifier = Modifier.padding(start = Space.s8))
        },
    ) {
        if (p.str("state") == "no_key")
            Column(
                if (phone) Modifier.fillMaxWidth() else Modifier.fillMaxSize(),
                Arrangement.spacedBy(Space.s12, Alignment.CenterVertically),
                Alignment.CenterHorizontally,
            ) {
                Text("Add a ${agentProvider(id)} key to load its models here.", style = T.bodySm, color = C.fg3)
                Btn("Add key", onKeys)
            }
        else {
            Column(if (phone) Modifier else Modifier.weight(1f).verticalScroll(rememberScrollState())) {
                for (m in shown) ModelLine(m, m.str("id") == inUse, usable(p, m), all) { onPick(m.str("id").orEmpty()) }
                if (models.isEmpty())
                    Empty(if (id == "local") "No model file on this PC." else "Its list was not read yet.")
            }
            Row(
                Modifier.fillMaxWidth().hairline().heightIn(min = 32.dp).padding(top = Space.s8),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s10),
            ) {
                val older = models.size - firstModels(p, inUse).size
                p.str("new_since")?.let {
                    Text(
                        "${models.count { m -> m.flag("new") }} new since ${monthDay(it)}",
                        style = T.meta,
                        color = C.fg,
                    )
                }
                if (id == "local") Text("Model files on this PC", style = T.meta, color = C.fg3)
                else if (p.str("state") != "ok")
                    Text(
                        p.str("read_at")?.let { "List from ${shortWhen(it)}" }.orEmpty(),
                        style = T.meta,
                        color = C.fg3,
                    )
                else if (older > 0)
                    Text(
                        if (all) "Fewer models" else "${plural(older, "older model")} ›",
                        style = T.meta,
                        color = C.fg3,
                        modifier = Modifier.press { all = !all },
                    )
                Spacer(Modifier.weight(1f))
                when (p.str("state")) {
                    "refused" -> Btn("Open keys", onKeys, size = BtnSize.Row)
                    "not_reached" ->
                        Btn(
                            "Try again",
                            { ops.run("catalog.refresh", args("provider" to id)) },
                            enabled = !ops.busy,
                            size = BtnSize.Row,
                        )
                    else -> if (id == "local") Btn("Local models", onKeys, size = BtnSize.Row)
                }
            }
        }
    }
}

@Composable
private fun ModelLine(m: JsonObject, on: Boolean, enabled: Boolean, id: Boolean, onPick: () -> Unit) {
    val shape = RoundedCornerShape(Radius.xl)
    Row(
        Modifier.fillMaxWidth()
            .height(42.dp)
            .clip(shape)
            .background(fade(if (on) C.tint3 else Color.Transparent))
            .selectable(on, enabled = enabled, role = Role.RadioButton, onClick = onPick)
            .alpha(if (enabled || on) 1f else 0.42f)
            .padding(horizontal = Space.s10),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        Box(
            Modifier.size(16.dp)
                .then(
                    if (on || enabled) Modifier.border(if (on) 5.dp else 1.5.dp, if (on) C.fg else C.fg5, CircleShape)
                    else Modifier.dashed(8.dp, C.fg5)
                )
        )
        Column(Modifier.weight(1f)) {
            Row(
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(Space.s8),
            ) {
                Text(
                    m.str("name").orEmpty(),
                    style = T.bodySm,
                    color = C.fg,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                if (m.flag("new"))
                    Text(
                        "New",
                        style = T.caption,
                        color = C.black,
                        modifier = Modifier.clip(CircleShape).background(C.fg).padding(horizontal = Space.s8),
                    )
            }
            Text(
                m.long("bytes")?.let { "${it / 100_000_000 / 10.0} GB" }
                    ?: listOfNotNull(
                            contextSize(m.long("context")).ifEmpty { null }?.let { "$it tokens of context" },
                            m.str("id").takeIf { id },
                        )
                        .joinToString(" · ")
                        .ifEmpty { m.str("id").orEmpty() },
                style = T.meta,
                color = C.fg4,
                maxLines = 1,
            )
        }
        val until = m.str("until")
        if (until != null) Text("Limited until ${shortWhen(until)}", style = T.meta, color = C.warn)
        else if (m.str("bytes") != null)
            Text(if (m.flag("loaded")) "Loaded" else "Loads on first use", style = T.meta, color = C.fg4)
    }
}
