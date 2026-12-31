package com.aston4215.clark.ui

import androidx.compose.animation.core.Animatable
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.graphics.Color
import kotlinx.serialization.json.JsonObject

// The Agents boards' own pieces (AgentsWin, AgentDetailWin, NewAgentWin, AgentsPhone, AgentDetailPhone) that Kit.kt
// does not have; each follows the board's inline styles.

/** What a state word looks like: its dot, its words and their colour. */
data class Look(val dot: Color, val word: String, val color: Color = C.fg3) {
    val halo
        get() = dot.lit
}

/**
 * What a state's colour says, the same on every page: works now, waits for the owner or is limited, failed, everything
 * else, and switched off or not there. The words are each page's own.
 */
enum class Means(private val dot: Color, private val ink: Color) {
    Live(C.ok, C.ok),
    Owner(C.warn, C.warn),
    Failed(C.danger, C.danger),
    Rest(C.fg4, C.fg3),
    Off(C.fg5, C.fg4);

    /** [quiet]: a line under a name, or a place in an order, where the dot alone says that it works. */
    fun look(word: String, quiet: Boolean = false) = Look(dot, word, if (quiet) C.fg3 else ink)
}

/**
 * An Agent's state as the boards show it (Off, Needs you, No model, Limited, Running, Waiting, Queued, Idle); a problem
 * wins, but not over Off (as [orbState]). [until]: a limit's end.
 */
fun agentLook(state: String?, problem: Boolean = false, until: String? = null): Look =
    when {
        state == "off" -> Means.Off.look("Off")
        problem -> Means.Failed.look("Problem")
        state == "needs_you" -> Means.Owner.look("Needs you")
        state == "no_model" -> Means.Owner.look("No model")
        state == "limited" -> Means.Owner.look("Limited until ${until?.let(::shortWhen).orEmpty()}")
        state == "running" -> Means.Live.look("Running")
        state == "waiting" -> Means.Rest.look("Waiting")
        state == "queued" -> Means.Rest.look("Queued")
        else -> Means.Rest.look("Idle")
    }

/** `provider/model` of an Agent's model, a session or a run. */
internal fun modelId(o: JsonObject) = "${o.str("provider")}/${o.str("model")}"

/**
 * `anthropic/claude-sonnet-5-5` as "Claude Sonnet 5.5"; [short] leaves "Claude" out and calls a local model "Local".
 */
fun modelName(pair: String?, short: Boolean = false): String {
    if (pair.isNullOrBlank()) return "No model"
    val (provider, model) = pair.split("/", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
    if (short && provider == "local") return "Local"
    val words = mutableListOf<String>()
    for (part in model.split("-", "_")) {
        val last = words.lastOrNull()
        if (part.all(Char::isDigit) && last != null && last.first().isDigit()) words[words.size - 1] = "$last.$part"
        else
            words +=
                if (part.length <= 3 && part.any(Char::isLetter) && part.none(Char::isDigit)) part.uppercase()
                else part.replaceFirstChar { it.uppercase() }
    }
    val name = words.joinToString(" ")
    return if (short) name.removePrefix("Claude ") else name
}

/** 0 to 1 once, when a chart first shows (bars grow from the baseline); 1 at once with reduced motion. */
@Composable
fun rememberGrow(): Float {
    val grow = remember { Animatable(if (Motion.reduced.value) 1f else 0f) }
    LaunchedEffect(Unit) { grow.animateTo(1f, Motion.spec(600)) }
    return grow.value
}
