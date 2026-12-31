package com.aston4215.clark.ui

import androidx.compose.runtime.Immutable
import kotlinx.serialization.json.JsonObject

/** The feed as the app holds it: items newest first, unique by id, and the feed's state (ui_api/feed.py). */
data class FeedSnapshot(
    val items: List<JsonObject> = emptyList(),
    val state: JsonObject? = null,
    val loaded: Boolean = false,
) {
    /**
     * Items replace the ones with their id, [removed] ids go; `state` replaces the state when it is not null. Merged
     * once = loaded.
     */
    fun merge(changed: List<JsonObject>, newState: JsonObject?, removed: List<String> = emptyList()): FeedSnapshot {
        val byId = LinkedHashMap<String, JsonObject>()
        for (item in items + changed) byId[item.str("id") ?: continue] = item
        byId.keys.removeAll(removed.toSet())
        return FeedSnapshot(byId.values.sortedByDescending { it.str("at") ?: "" }, newState ?: state, loaded = true)
    }
}

/** The newest `at` of Core's unread reports in the feed: what `reports.read` marks once they are shown. */
fun unreadThrough(items: List<JsonObject>): String? = items.filter(::isUnreadReport).maxOfOrNull { it.str("at") ?: "" }

/**
 * One of Core's reports that `reports.read` marks: not read, not streaming, a report or an unheard conversation answer.
 */
fun isUnreadReport(it: JsonObject): Boolean =
    it.str("kind") == "message" &&
        it.str("from") == "core" &&
        !it.flag("read") &&
        !it.flag("streaming") &&
        (it.str("label") == "report" || (it.str("label") == "conversation" && it.flag("unheard")))

/** A row of the conversation: a message, or a closed talk or call with what was [said] in it, oldest first (D-FJ). */
@Immutable data class ChatRow(val item: JsonObject, val said: List<JsonObject> = emptyList())

/** Clark's first words are stored just before the conversation they open. */
private const val OPENING_SECONDS = 5

/**
 * The rows of [items] (newest first), and what was said in the [open] talk (`state.conversation`). The owner's spoken
 * words and Clark's conversation answers of a talk's or answered call's time go into its card; what the owner typed
 * meanwhile, the answers to that, and reports stay outside.
 */
fun chatRows(items: List<JsonObject>, open: JsonObject?): Pair<List<ChatRow>, List<JsonObject>> {
    class Talk(val id: String?, val from: Long, val to: Long) {
        val said = ArrayList<JsonObject>()
    }
    val talks = items.mapNotNull { i ->
        val from =
            when (i.str("kind")) {
                "talk" -> i.str("at")
                "call" -> i.str("answered_at")
                else -> null
            }
        val to = i.str("ended_at")
        if (from == null || to == null) null else Talk(i.str("id"), isoSeconds(from), isoSeconds(to))
    }
    val now = open?.str("since")?.let { Talk(null, isoSeconds(it), Long.MAX_VALUE) }
    val all = talks + listOfNotNull(now)
    val inside = HashSet<String?>()
    var typed = 0L // when the owner's newest message so far was typed; 0: it was spoken
    if (all.isNotEmpty())
        for (m in items.asReversed()) {
            if (m.str("kind") != "message") continue
            val at = isoSeconds(m.str("at").orEmpty())
            val owner = m.str("from") != "core"
            if (owner) typed = if (m.flag("spoken")) 0 else at
            val spoken =
                if (owner) m.flag("spoken")
                else m.str("label") == "conversation" && !m.flag("unheard") && !m.flag("error")
            if (!spoken) continue
            val talk =
                all.firstOrNull { at in it.from..it.to }
                    ?: all.firstOrNull { !owner && at in it.from - OPENING_SECONDS..it.to }
                    ?: continue
            if (!owner && typed >= talk.from) continue
            talk.said += m
            inside += m.str("id")
        }
    return items
        .filter { it.str("id") !in inside }
        .map { i -> ChatRow(i, talks.firstOrNull { it.id == i.str("id") }?.said.orEmpty()) } to now?.said.orEmpty()
}
