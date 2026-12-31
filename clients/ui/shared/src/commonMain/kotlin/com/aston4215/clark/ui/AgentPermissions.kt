package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// An Agent's permissions: how a change is written, and the panel both widths show (E-13, E-14).

/** [base] with one permission set: an empty list, an empty object or false leaves the key out (nothing granted). */
fun withPerm(base: JsonObject?, key: String, value: JsonElement?): JsonObject {
    val out = (base ?: EMPTY).toMutableMap()
    val empty =
        value == null ||
            (value is JsonArray && value.isEmpty()) ||
            (value is JsonObject && value.isEmpty()) ||
            (value is JsonPrimitive && !value.isString && value.content == "false")
    if (empty) out.remove(key) else out[key] = value!!
    return JsonObject(out)
}

/** A list permission with [item] added or (with [add] false) taken out, kept in the order it was granted. */
fun listPerm(base: JsonObject?, key: String, item: String, add: Boolean): JsonObject {
    val now = base?.let { strings(it, key) }.orEmpty()
    return withPerm(base, key, JsonArray((if (add) (now + item).distinct() else now - item).map(::JsonPrimitive)))
}

/** `device_paths` with [folder] added to or taken from [device]; a device left with no folder goes. */
fun devicePathPerm(base: JsonObject?, device: String, folder: String, add: Boolean): JsonObject {
    val now = base?.obj("device_paths") ?: EMPTY
    val folders = strings(now, device)
    val next = if (add) (folders + folder).distinct() else folders - folder
    val map =
        now.toMutableMap().apply {
            if (next.isEmpty()) remove(device) else put(device, JsonArray(next.map(::JsonPrimitive)))
        }
    return withPerm(base, "device_paths", JsonObject(map))
}

/** One permission with a list behind it: what its dialog offers. */
private class Choice(
    val key: String,
    val title: String,
    val help: String,
    /** Value and name of everything there is to allow; null while it is read. */
    val all: List<Pair<String, String>>?,
    val empty: String,
)

/** A permission's names on one line: "None", or the first ones. */
internal fun granted(names: List<String>): String =
    if (names.size > 3) "${names.take(2).joinToString(", ")} and ${names.size - 2} more"
    else names.joinToString(", ").ifEmpty { "None" }

/**
 * An Agent's permissions, one row each, written at once with a "Saved" toast: accounts and MCP servers come from
 * Connections, devices and credentials from Devices, folders from the folder picker. [draft] is the whole permissions
 * object, shared with the approval policy and the terminal switch, so that no write takes another's back. [core]
 * (human_channel) sees and may cancel all work whatever `oversee` says (agent/tools/oversight.py), so its page has no
 * row for that.
 */
@Composable
internal fun PermissionsPanel(
    client: UiClient,
    name: String,
    draft: Draft<JsonObject?>,
    core: Boolean,
    save: (JsonObject) -> Unit,
) {
    val connections = watchedAs<ConnectionsView>(client, "connections")
    val devicesView = watched(client, "devices") { it }
    var choosing by remember { mutableStateOf<String?>(null) }
    var folders by remember { mutableStateOf(false) }
    val perms = draft.shown
    fun held(key: String) = perms?.let { strings(it, key) }.orEmpty()
    val deviceNames =
        devicesView?.rows("devices")?.associate { d ->
            d.str("id").orEmpty().let { it to (d.str("name")?.ifBlank { null } ?: it) }
        }
    fun device(id: String) = deviceNames?.get(id) ?: id
    val on: (String, Boolean) -> Unit = { key, value -> save(withPerm(draft.shown, key, JsonPrimitive(value))) }

    val accounts =
        Choice(
            "google_accounts",
            "Google accounts",
            "$name can read and change Gmail, Calendar and Drive of these accounts.",
            connections?.google?.map { it.email to it.email },
            "No Google account is connected. Accounts are added on the Connections page.",
        )
    val device =
        Choice(
            "devices",
            "Device use",
            "$name can see and operate these devices.",
            deviceNames?.toList(),
            "No device is registered. Devices are added on the Devices page.",
        )
    val mcp =
        Choice(
            "mcp",
            "MCP servers",
            "$name can use the tools of these servers.",
            connections?.mcp?.map { it.name to if (it.enabled) it.name else "${it.name} (off)" },
            "No MCP server is connected. Servers are added on the Connections page.",
        )
    val credentials =
        Choice(
            "credentials",
            "Credentials",
            "$name can sign in with these in the browser. It does not see the passwords.",
            devicesView?.rows("credentials")?.mapNotNull { it.str("name") }?.map { it to it },
            "No credential is stored. Credentials are added on the Browser page.",
        )
    @Composable
    fun list(icon: Glyph, c: Choice, first: Boolean = false) {
        val now = held(c.key)
        PermLine(c.title, granted(now.map { v -> c.all?.firstOrNull { it.first == v }?.second ?: v }), icon, first) {
            Btn(if (now.isEmpty()) "Allow" else "Change", { choosing = c.key })
        }
    }
    val byDevice = perms?.obj("device_paths") ?: EMPTY
    list(I.mail, accounts, first = true)
    val places = held("paths") + byDevice.keys.flatMap { d -> strings(byDevice, d).map { "${device(d)}: $it" } }
    PermLine("Folders", granted(places), I.folder) {
        Btn(if (places.isEmpty()) "Allow" else "Change", { folders = true })
    }
    list(I.phone, device)
    list(I.connections, mcp)
    list(I.key, credentials)
    PermLine("Memory", icon = I.memory) {
        SelectField(
            perms?.str("memory") ?: "write",
            listOf("write" to "Read and write", "read" to "Read only", "none" to "None"),
            { save(withPerm(draft.shown, "memory", if (it == "write") null else JsonPrimitive(it))) },
            Modifier.width(160.dp),
        )
    }
    if (!core)
        PermLine("Other agents’ work", icon = I.agents) {
            SelectField(
                perms?.str("oversee") ?: "",
                listOf("" to "None", "team" to "Team, can cancel", "all" to "All, read only"),
                { save(withPerm(draft.shown, "oversee", if (it.isEmpty()) null else JsonPrimitive(it))) },
                Modifier.width(160.dp),
            )
        }
    PermRow("Web search", perms?.flag("web") == true, draft.saving, "Searches the web and reads pages.", I.web) {
        on("web", it)
    }
    PermRow("Browser", perms?.flag("browser") == true, draft.saving, "Uses websites with your sign-ins.", I.laptop) {
        on("browser", it)
    }
    PermRow(
        "Health data",
        perms?.flag("health") == true,
        draft.saving,
        "The data is sent to the provider of $name’s model.",
        I.heart,
    ) {
        on("health", it)
    }

    listOf(accounts, device, mcp, credentials)
        .firstOrNull { it.key == choosing }
        ?.let { c ->
            Dialog(
                c.title,
                { choosing = null },
                width = 520.dp,
                buttons = { Btn("Done", { choosing = null }, kind = Kind.Primary) },
            ) {
                DialogText(c.help)
                val now = held(c.key)
                // what is allowed stays in the list after it was removed elsewhere: only so can it be taken away
                val rows = c.all.orEmpty() + (now - c.all.orEmpty().map { it.first }.toSet()).map { it to it }
                if (rows.isEmpty()) DialogText(if (c.all == null) "Loading…" else c.empty, C.fg4)
                Column {
                    rows.forEachIndexed { i, (value, label) ->
                        PermRow(label, value in now, draft.saving, first = i == 0) {
                            save(listPerm(draft.shown, c.key, value, it))
                        }
                    }
                }
            }
        }
    if (folders)
        FoldersDialog(client, name, draft, held("devices").map { it to device(it) }, ::device, save) { folders = false }
}

/** The folders an Agent may use, on the Main PC and on the devices it may use; the picker adds one (E-14). */
@Composable
private fun FoldersDialog(
    client: UiClient,
    name: String,
    draft: Draft<JsonObject?>,
    devices: List<Pair<String, String>>,
    device: (String) -> String,
    save: (JsonObject) -> Unit,
    onDone: () -> Unit,
) {
    var place by remember { mutableStateOf("") } // "": the Main PC, else a device's id
    var picking by remember { mutableStateOf(false) }
    var typed by remember { mutableStateOf("") }
    val perms = draft.shown
    val byDevice = perms?.obj("device_paths") ?: EMPTY
    val places = listOf("" to "Main PC") + (devices + byDevice.keys.map { it to device(it) }).distinctBy { it.first }
    val now = if (place.isEmpty()) perms?.let { strings(it, "paths") }.orEmpty() else strings(byDevice, place)
    fun put(folder: String, add: Boolean) =
        save(
            if (place.isEmpty()) listPerm(draft.shown, "paths", folder, add)
            else devicePathPerm(draft.shown, place, folder, add)
        )
    fun add() {
        if (typed.isBlank()) return
        put(typed.trim(), true)
        typed = ""
    }
    Dialog("Folders", onDone, width = 520.dp, buttons = { Btn("Done", onDone, kind = Kind.Primary) }) {
        DialogText("$name can read, change and delete everything in these folders.")
        if (places.size > 1) ChoiceChips(places, place) { place = it }
        Column {
            now.forEachIndexed { i, folder ->
                PermLine(folder, first = i == 0, icon = I.folder) {
                    Btn(
                        "Remove",
                        { put(folder, false) },
                        Modifier.flushEnd(),
                        kind = Kind.QuietDanger,
                        size = BtnSize.Row,
                    )
                }
            }
            if (now.isEmpty()) Empty("No folder is allowed.")
        }
        if (place.isEmpty()) Btn("Add folder…", { picking = true }, icon = I.plus)
        else {
            // A device names its folders to Core only for an Agent that may already use them, so this one is typed.
            Input(
                typed,
                { typed = it },
                label = "Folder on ${device(place)}",
                placeholder = "/storage/emulated/0/Download",
                mono = true,
                onSubmit = ::add,
            )
            Btn("Add folder", ::add, enabled = typed.isNotBlank())
            if (devices.none { it.first == place })
                DialogText("Device use is not allowed for this device, so its folders have no effect.", C.warn)
        }
    }
    if (picking)
        FolderPicker(
            client,
            {
                picking = false
                put(it, true)
            },
        ) {
            picking = false
        }
}

/** A permission's row: its name, what is allowed under it, the control at the right. */
@Composable
internal fun PermLine(
    title: String,
    sub: String? = null,
    icon: Glyph? = null,
    first: Boolean = false,
    trailing: @Composable RowScope.() -> Unit,
) {
    val phone = isPhone()
    Row(
        Modifier.fillMaxWidth()
            .hairline(!first)
            .heightIn(min = if (phone) 52.dp else 44.dp)
            .padding(vertical = Space.s6),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s12),
    ) {
        if (icon != null) Icon(icon, 16.dp, C.fg3)
        Column(Modifier.weight(1f)) {
            Text(title, style = rowText(), color = C.fg, maxLines = 2, overflow = TextOverflow.Ellipsis)
            if (sub != null) Text(sub, style = T.meta, color = C.fg4, maxLines = 2, overflow = TextOverflow.Ellipsis)
        }
        trailing()
    }
}

/** A switch permission: its name with a [note] under it, the switch at the right. */
@Composable
fun PermRow(
    title: String,
    on: Boolean,
    saving: Boolean = false,
    note: String? = null,
    icon: Glyph? = null,
    first: Boolean = false,
    onChange: (Boolean) -> Unit,
) = PermLine(title, note, icon, first) { Toggle(on, Modifier.semanticsLabel(title), saving, onChange) }
