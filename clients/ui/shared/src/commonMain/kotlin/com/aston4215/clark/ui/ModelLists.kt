package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import kotlinx.serialization.json.JsonObject

// The providers' live model lists (view `catalog`, D-FQ), for every place where the owner picks a model.

/** A provider's name; this PC's own models are one here. */
internal fun agentProvider(p: String?): String = if (p == "local") "This PC" else providerName(p)

/** Whether the owner can pick [m] of [p] now: the provider answers for this key and no limit holds it. */
internal fun usable(p: JsonObject, m: JsonObject): Boolean = p.str("state") == "ok" && m.str("until") == null

/** The models that can be picked now: `provider/id` to its name. */
internal fun modelChoices(catalog: JsonObject?): List<Pair<String, String>> =
    catalog?.rows("providers").orEmpty().flatMap { p ->
        p.rows("models")
            .filter { usable(p, it) }
            .map { "${p.str("provider")}/${it.str("id")}" to it.str("name").orEmpty() }
    }

/**
 * The name the lists give `provider/id`, also when it cannot be picked now; one they do not have is named after its id.
 */
internal fun listedName(catalog: JsonObject?, pair: String): String =
    catalog
        ?.rows("providers")
        .orEmpty()
        .firstOrNull { it.str("provider") == pair.substringBefore("/") }
        ?.rows("models")
        ?.firstOrNull { it.str("id") == pair.substringAfter("/") }
        ?.str("name") ?: modelName(pair)

/** A line per provider whose list could not be read: how old the one Clark has is, and Try again. */
@Composable
internal fun ListsNotRead(catalog: JsonObject?, ops: OpRunner) {
    for (p in catalog?.rows("providers").orEmpty().filter { it.str("state") == "not_reached" }) {
        val name = agentProvider(p.str("provider"))
        Row(
            Modifier.fillMaxWidth().padding(bottom = Space.s8),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(Space.s12),
        ) {
            Text(
                "$name’s list could not be read, so its models cannot be picked. " +
                    (p.str("read_at")?.let { "Last read ${atWhen(it)}." } ?: "It was never read."),
                style = T.meta,
                color = C.warn,
                modifier = Modifier.weight(1f),
            )
            Btn("Try again", { ops.run("catalog.refresh", args("provider" to p.str("provider"))) }, enabled = !ops.busy)
        }
    }
}
