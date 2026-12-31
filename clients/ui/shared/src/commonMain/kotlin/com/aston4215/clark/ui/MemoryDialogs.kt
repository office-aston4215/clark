package com.aston4215.clark.ui

import androidx.compose.animation.animateContentSize
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.delay
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// The dialogs of the Memory page: something to remember, the names of a person or thing, two that are one.

/** Where a source's folder is. */
private enum class SourceAt(val title: String) {
    Pc("Main PC"),
    Drive("Google Drive"),
}

/** A folder of Google Drive; [id] null: My Drive itself. */
private data class DriveFolder(val id: String?, val name: String)

/** Add memory: [start] 0 a note, 1 a document from text, 2 a folder to read. */
@Composable
internal fun AddDialog(client: UiClient, ops: OpRunner, start: Int, close: () -> Unit) {
    var tab by remember { mutableStateOf(start) }
    var text by remember { mutableStateOf("") }
    var title by remember { mutableStateOf("") }
    var place by remember { mutableStateOf(SourceAt.Pc) }
    var path by remember { mutableStateOf("") }
    var account by remember { mutableStateOf("") }
    var picked by remember { mutableStateOf<DriveFolder?>(null) }
    var typedId by remember { mutableStateOf("") } // under Advanced, it goes before the picked one
    var browsing by remember { mutableStateOf(false) }
    val drives =
        watched(client, "connections") { v ->
            v?.rows("google")?.filter { "Drive" in strings(it, "services") }?.mapNotNull { it.str("email") }
        }
    val reader = account.trim().ifEmpty { drives?.firstOrNull().orEmpty() }
    val folderId = typedId.trim().removePrefix("drive:").ifEmpty { picked?.id.orEmpty() }
    val ready =
        !ops.busy &&
            when (tab) {
                0 -> text.isNotBlank()
                1 -> title.isNotBlank() && text.isNotBlank()
                else -> if (place == SourceAt.Pc) path.isNotBlank() else folderId.isNotEmpty() && reader.isNotEmpty()
            }
    fun add() {
        if (!ready) return
        val (op, args) =
            when {
                tab == 0 -> "mem.add" to args("content" to text.trim())
                tab == 1 -> "mem.doc" to args("title" to title.trim(), "text" to text)
                place == SourceAt.Pc -> "ingest.add" to args("target" to path.trim())
                else ->
                    "ingest.add" to
                        args(
                            "target" to "drive:$folderId",
                            "account" to reader,
                            "name" to picked?.name?.takeIf { typedId.isBlank() },
                        )
            }
        ops.run(op, args, toast = "Saved") { close() }
    }
    Dialog(
        "Add memory",
        close,
        width = 520.dp,
        buttons = {
            Btn("Cancel", close)
            Btn("Add", ::add, kind = Kind.Primary, enabled = ready)
        },
    ) {
        Tabs(
            listOf("Note", "Document", "Folder"),
            tab,
            {
                tab = it
                ops.problem = null
            },
            halo = false,
        )
        when (tab) {
            0 -> Input(text, { text = it }, Modifier.fillMaxWidth(), label = "Note", lines = 4)
            1 -> {
                Input(title, { title = it }, Modifier.fillMaxWidth(), label = "Title", last = false)
                Input(text, { text = it }, Modifier.fillMaxWidth(), label = "Text", lines = 5)
            }
            else -> {
                FormPart("Location") { ChoiceChips(SourceAt.entries.map { it to it.title }, place) { place = it } }
                if (place == SourceAt.Pc) {
                    FormPart("Folder") {
                        Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s12), Alignment.CenterVertically) {
                            Icon(I.folder, 16.dp, C.fg3)
                            Plain(
                                path.ifBlank { "No folder chosen" },
                                Modifier.weight(1f),
                                if (path.isBlank()) C.fg3 else C.fg,
                                lines = 2,
                            )
                            Btn("Choose folder", { browsing = true })
                        }
                    }
                    Fold("Advanced") {
                        Input(
                            path,
                            { path = it },
                            Modifier.fillMaxWidth(),
                            label = "Path on the Main PC",
                            mono = true,
                            onSubmit = ::add,
                        )
                    }
                } else {
                    if (drives != null && drives.size > 1)
                        FormPart("Google account") {
                            ChoiceChips(drives.map { it to it }, reader) {
                                account = it
                                picked = null
                            }
                        }
                    if (reader.isNotEmpty()) key(reader) { DriveFolders(client, reader, picked) { picked = it } }
                    else if (drives != null)
                        DialogText("No Google account with access to Drive is connected. Add one in Connections.")
                    Fold("Advanced") {
                        Input(
                            typedId,
                            { typedId = it },
                            Modifier.fillMaxWidth(),
                            label = "Drive folder ID",
                            placeholder = "Replaces the selection above",
                            mono = true,
                            onSubmit = ::add,
                        )
                        Input(
                            account,
                            {
                                account = it
                                picked = null
                            },
                            Modifier.fillMaxWidth(),
                            label = "Google account",
                            placeholder = reader,
                            field = Field.Email,
                            onSubmit = ::add,
                        )
                    }
                }
            }
        }
        DialogText(
            when {
                tab == 0 -> "Stored as your own statement and linked to the people and things it names."
                tab == 1 -> "Split into passages and linked to the people and things it names."
                place == SourceAt.Pc ->
                    "Reads every file in the folder, then each file that changes. The files are not modified."
                else ->
                    "Reads every file in the folder, then checks for changes every hour. The files are not modified."
            },
            C.fg4,
        )
        ProblemLine(ops.problem)
    }
    if (browsing)
        FolderPicker(
            client,
            {
                path = it
                browsing = false
            },
        ) {
            browsing = false
        }
}

/** The folders of [account]'s Drive, one level at a time: a click picks one, its arrow opens it. */
@Composable
private fun DriveFolders(
    client: UiClient,
    account: String,
    picked: DriveFolder?,
    onPick: (DriveFolder?) -> Unit,
) {
    var way by remember { mutableStateOf(listOf(DriveFolder(null, "My Drive"))) }
    var folders by remember { mutableStateOf<List<DriveFolder>?>(null) }
    var failed by remember { mutableStateOf<String?>(null) }
    var again by remember { mutableStateOf(0) }
    LaunchedEffect(way, again) {
        folders = null
        failed = null
        val a = client.call("ingest.drive_folders", args("account" to account, "parent" to way.last().id))
        if (a.ok)
            folders = a.data?.rows("folders").orEmpty().map { DriveFolder(it.str("id"), it.str("name").orEmpty()) }
        else failed = a.message ?: a.code ?: "Clark did not answer."
    }
    fun go(to: List<DriveFolder>) {
        way = to
        onPick(to.last().takeIf { it.id != null }) // an opened folder is the choice until one in it is
    }
    FormPart("Folder in $account") {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(Space.s6)) {
            if (way.size > 1) IconBtn(I.back, "Up one level", { go(way.dropLast(1)) })
            Quiet(way.joinToString(" › ") { it.name }, lines = 2)
        }
        val shown = folders
        val why = failed
        Column(
            Modifier.fillMaxWidth().heightIn(max = 260.dp).verticalScroll(rememberScrollState()),
            Arrangement.spacedBy(Space.s8),
        ) {
            when {
                why != null -> {
                    ProblemLine(why)
                    Btn("Try again", { again++ })
                }
                shown == null -> rememberBones().Rows(3, 44.dp, trail = null)
                shown.isEmpty() -> Quiet("No folders in here.")
                else ->
                    for (f in shown) key(f.id) {
                        ChoiceCard(
                            f.name,
                            null,
                            picked?.id == f.id,
                            lead = { Icon(I.folder, 16.dp, C.fg3) },
                            tail = { IconBtn(I.chevronRight, "Open ${f.name}", { go(way + f) }) },
                        ) {
                            onPick(f)
                        }
                    }
            }
        }
    }
}

/** The types an entity can have (ENTITY_TYPES of core/src/clark/memory/server/contracts.py; no other is stored). */
private val TYPES = listOf("person", "organization", "place", "device", "account", "project", "other")

@Composable
internal fun EntityEditDialog(
    ops: OpRunner,
    e: JsonObject,
    close: () -> Unit,
    merge: () -> Unit,
    done: () -> Unit,
) {
    val had = strings(e, "aliases")
    var name by remember { mutableStateOf(e.str("name").orEmpty()) }
    var type by remember { mutableStateOf(e.str("type").orEmpty()) }
    val aliases = remember { Entries(had) }
    val ready = name.isNotBlank() && type.isNotBlank() && !ops.busy
    fun save() {
        if (!ready || !aliases.add()) return
        val now = aliases.all
        ops.run(
            "mem.entity_edit",
            args(
                "id" to e.str("id"),
                "name" to name.trim().takeIf { it != e.str("name") },
                "type" to type.trim().takeIf { it != e.str("type") },
                "add_aliases" to
                    (now - had.toSet()).takeIf { it.isNotEmpty() }?.let { JsonArray(it.map(::JsonPrimitive)) },
                "remove_aliases" to
                    (had - now.toSet()).takeIf { it.isNotEmpty() }?.let { JsonArray(it.map(::JsonPrimitive)) },
            ),
            toast = "Saved",
        ) {
            done()
        }
    }
    Dialog(
        "Edit ${entityName(e)}",
        close,
        width = 520.dp,
        buttons = {
            Btn("Cancel", close)
            Btn("Save", ::save, kind = Kind.Primary, enabled = ready)
        },
    ) {
        Input(name, { name = it }, Modifier.fillMaxWidth(), label = "Name", onSubmit = ::save)
        FormPart("Type") {
            ChoiceChips(TYPES.map { it to it.replaceFirstChar(Char::uppercase) }, type) { type = it }
        }
        EntryField(
            "Aliases",
            aliases,
            "Another name or address",
            help = "A memory that uses an alias is linked to this entry. A new name keeps the old one as an alias.",
        )
        Row(
            Modifier.fillMaxWidth().hairline().padding(top = Space.s14),
            Arrangement.spacedBy(Space.s12),
            Alignment.CenterVertically,
        ) {
            Column(Modifier.weight(1f)) {
                Plain("Merge")
                Quiet("Combines two entries for the same person or thing", lines = 2)
            }
            Btn("Merge with…", merge)
        }
        ProblemLine(ops.problem)
    }
}

@Composable
internal fun MergeDialog(client: UiClient, ops: OpRunner, e: JsonObject, close: () -> Unit, done: (String) -> Unit) {
    var find by remember { mutableStateOf("") }
    var found by remember { mutableStateOf<List<JsonObject>>(emptyList()) }
    var total by remember { mutableStateOf(0) }
    var into by remember { mutableStateOf<JsonObject?>(null) }
    LaunchedEffect(find) {
        // called here, not through ops: typing on cancels the read, so a late answer for older words never shows
        val q = find.trim()
        if (q.length < 2) {
            found = emptyList()
            total = 0
            into = null
            return@LaunchedEffect
        }
        delay(250) // read when the typing pauses, not on every key
        val r = client.call("mem.entities", args("name_contains" to q))
        if (!r.ok) {
            ops.problem = r.message ?: r.code
            return@LaunchedEffect
        }
        ops.problem = null
        val others = r.data?.rows("entities").orEmpty().filter { it.str("id") != e.str("id") }
        found = others.take(SHOWN_NAMES)
        total = maxOf(others.size, (r.data?.int("total") ?: 0) - 1)
        if (found.none { it.str("id") == into?.str("id") })
            into = null // only a choice that is still listed can be merged into
    }
    fun merge() {
        val t = into ?: return
        if (ops.busy) return
        ops.run("mem.entity_merge", args("from_id" to e.str("id"), "into" to t.str("id")), toast = "Merged") {
            done(t.str("id").orEmpty())
        }
    }
    Dialog(
        "Merge ${entityName(e)}",
        close,
        width = 520.dp,
        buttons = {
            Btn("Cancel", close)
            Btn("Merge", ::merge, kind = Kind.Primary, enabled = into != null && !ops.busy)
        },
    ) {
        Input(
            find,
            { find = it },
            Modifier.fillMaxWidth(),
            label = "Merge into",
            placeholder = "Search by name",
            onSubmit = ::merge,
        )
        Column(Modifier.animateContentSize(Motion.spec(Motion.PANEL))) {
            found.forEachIndexed { i, f ->
                ListRow(
                    f.str("name").orEmpty(),
                    sub = f.str("type"),
                    first = i == 0,
                    minHeight = 40.dp,
                    onClick = { into = f },
                ) {
                    if (into?.str("id") == f.str("id")) Icon(I.check, 14.dp, C.fg)
                }
            }
            if (found.size == SHOWN_NAMES) MoreNames(total)
        }
        DialogText(mergeLine(entityName(e), into?.let(::entityName)), C.fg3)
        ProblemLine(ops.problem)
    }
}

/** Which of the two stays. */
internal fun mergeLine(gone: String, stays: String?): String =
    if (stays == null) "The entry you select stays. $gone is merged into it."
    else
        "$stays stays. $gone is removed: its memories and relations move to $stays, and its names become aliases. " +
            "This cannot be undone."
