package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonObject

/**
 * A folder of the Main PC, walked to from the user's folders and the drives (`folders.list`) or typed (E-14). [onPick]
 * gets its path. A click opens a folder; the button takes the one that is open, whose path stands in the field.
 */
@Composable
internal fun FolderPicker(client: UiClient, onPick: (String) -> Unit, onDismiss: () -> Unit) {
    val ops = rememberOps(client)
    var at by remember { mutableStateOf<JsonObject?>(null) }
    var path by remember { mutableStateOf("") }
    fun open(to: String?) {
        ops.run("folders.list", args("path" to to)) {
            at = it
            path = it.str("path").orEmpty()
        }
    }
    fun pick() {
        if (path.isNotBlank()) onPick(path.trim())
    }
    LaunchedEffect(Unit) { open(null) }
    Dialog(
        "Select a folder",
        onDismiss,
        width = 520.dp,
        buttons = {
            Btn("Cancel", onDismiss)
            Btn("Select folder", ::pick, kind = Kind.Primary, enabled = path.isNotBlank())
        },
    ) {
        val now = at
        val here = now?.str("path")
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                here ?: "Main PC",
                style = T.bodySm,
                color = C.fg3,
                maxLines = 1,
                overflow = TextOverflow.StartEllipsis,
                modifier = Modifier.weight(1f),
            )
            // from a drive's root back to the starting places
            Btn("Up", { open(now?.str("parent")) }, icon = I.back, enabled = here != null && !ops.busy)
        }
        key(here) {
            Column(Modifier.fillMaxWidth().height(260.dp).verticalScroll(rememberScrollState())) {
                val rows = now?.rows("folders").orEmpty()
                rows.forEachIndexed { i, f ->
                    ListRow(
                        f.str("name").orEmpty(),
                        // a starting place says where it is
                        f.str("path").takeIf { here == null && it?.trimEnd('\\') != f.str("name") },
                        first = i == 0,
                        minHeight = if (isPhone()) 48.dp else 40.dp,
                        onClick = { open(f.str("path")) },
                    ) {
                        // the phone's rows have their own
                        if (!isPhone()) Icon(I.chevronRight, 12.dp, C.fg4, Modifier.padding(end = Space.s6))
                    }
                }
                if (now == null && ops.problem == null) rememberBones().run { Rows(5, 40.dp, trail = null) }
                else if (now != null && rows.isEmpty()) Empty("No folders here.")
                if (now?.flag("more") == true)
                    Text("Only the first ${rows.size} folders are shown.", style = T.meta, color = C.fg4)
            }
        }
        Input(path, { path = it }, label = "Path", placeholder = "D:\\Folder", mono = true, onSubmit = ::pick)
        ProblemLine(ops.problem)
    }
}
