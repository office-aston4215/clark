package com.aston4215.clark.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp

// A list the owner makes one entry at a time instead of typing commas: aliases, a credential's apps and sites.

/**
 * What is in the list, and what is typed but not added yet. [read] gives an entry as it is stored, null when the text
 * is none.
 */
internal class Entries(start: List<String>, private val read: (String) -> String? = { it.trim() }) {
    var all by mutableStateOf(start)
        private set

    var typed by mutableStateOf("")
        private set

    /** The typed text was refused by [read]. */
    var wrong by mutableStateOf(false)
        private set

    fun type(text: String) {
        typed = text
        wrong = false
    }

    /** Adds [text]; false while it is no entry. A form calls it on Save, so that what was typed is not lost. */
    fun add(text: String = typed): Boolean {
        val entry = if (text.isBlank()) "" else read(text)
        wrong = entry == null
        if (entry == null) return false
        if (entry.isNotEmpty() && entry !in all) all = all + entry
        typed = ""
        return true
    }

    fun remove(entry: String) {
        all = all - entry
    }
}

/** The entries as pills with a remove button, under the field that adds one. [wrong]: what a refused text should be. */
@OptIn(ExperimentalLayoutApi::class)
@Composable
internal fun EntryField(
    label: String,
    entries: Entries,
    placeholder: String,
    wrong: String = "",
    help: String? = null,
    suggested: List<String> = emptyList(),
    word: (String) -> String = { it },
) =
    FormPart(label, Modifier.fillMaxWidth()) {
        Row(horizontalArrangement = Arrangement.spacedBy(Space.s8), verticalAlignment = Alignment.CenterVertically) {
            Input(
                entries.typed,
                entries::type,
                Modifier.weight(1f).semanticsLabel(label),
                placeholder = placeholder,
                onSubmit = { entries.add() },
            )
            Btn("Add", { entries.add() }, enabled = entries.typed.isNotBlank())
        }
        if (entries.wrong) Text(wrong, style = T.meta, color = C.dangerFg)
        val more = suggested.filter { it !in entries.all }
        if (entries.all.isNotEmpty() || more.isNotEmpty())
            ChipFlow {
                for (e in entries.all) Entry(word(e)) { entries.remove(e) }
                for (s in more) ChoiceChip(word(s), false, I.plus, several = true) { entries.add(s) }
            }
        if (help != null) Text(help, style = T.meta, color = C.fg4)
    }

@Composable
private fun Entry(text: String, onRemove: () -> Unit) =
    Row(
        Modifier.touchTarget()
            .height(controlHeight())
            .border(1.dp, C.fg3, CircleShape)
            .padding(start = Space.s14, end = Space.s4),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(Space.s4),
    ) {
        Text(
            text,
            Modifier.weight(1f, fill = false),
            style = rowText(),
            color = C.fg,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
        )
        IconBtn(
            I.close,
            "Remove $text",
            onRemove,
            size = if (isPhone()) 32.dp else 22.dp,
            iconSize = 10.dp,
            shape = CircleShape,
            color = C.fg3,
        )
    }
