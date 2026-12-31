package com.aston4215.clark.ui

import androidx.compose.ui.graphics.Color
import kotlin.math.abs
import kotlin.math.roundToLong
import kotlin.time.Clock
import kotlin.time.ExperimentalTime
import kotlin.time.Instant
import kotlinx.serialization.json.JsonObject

// What the Devices page says about the view `devices` and about sessions; how it looks is in DeviceStage and
// DeviceLists.

// ---- what a credential is bound to (shared/src/clark/common/credentials.py has the same rules)

/** A credential's internal name, which an Agent uses. */
internal val CREDENTIAL = Regex("[a-z0-9][a-z0-9._-]{0,63}")
private val APP = Regex("[A-Za-z0-9][A-Za-z0-9._-]*")
private val HOST = Regex("([a-z0-9-]+\\.)+[a-z0-9-]{2,}")
private val SECOND_LEVEL = setOf("ac", "co", "com", "edu", "go", "gov", "ne", "net", "or", "org", "re") // kaist.ac.kr

/** The name of an app as it is stored, null when [text] is none. */
internal fun appOf(text: String): String? = text.trim().takeIf(APP::matches)

/** The host of a typed host name or a pasted address, null when [text] is neither. */
internal fun hostOf(text: String): String? =
    text
        .trim()
        .lowercase()
        .substringAfter("://")
        .substringBefore('/')
        .substringBefore('?')
        .substringBefore('#')
        .substringAfterLast('@')
        .substringBefore(':')
        .removeSuffix(".")
        .takeIf(HOST::matches)

/** "excel.exe" is "Excel"; an Android package stays as it is, since its label is not known here. */
internal fun appWord(app: String): String =
    if (app.count { it == '.' } > 1) app else app.removeSuffix(".exe").replaceFirstChar(Char::uppercase)

/** A valid internal name none of [taken] has: of the first site ("portal-kaist"), else of the first app. */
internal fun credentialName(sites: List<String>, apps: List<String>, taken: Collection<String>): String {
    val base =
        sites.firstOrNull()?.removePrefix("www.")?.split('.')?.let { l ->
            l.dropLast(if (l.size > 2 && l.last().length == 2 && l[l.size - 2] in SECOND_LEVEL) 2 else 1)
                .joinToString("-")
        }
            ?: apps.firstOrNull()?.lowercase()?.let { a ->
                val l = a.split('.')
                if (l.size > 2) l[1] else a.removeSuffix(".exe") // com.netflix.mediaclient
            }
            ?: ""
    val name = base.trimStart { it !in 'a'..'z' && it !in '0'..'9' }.take(60).ifEmpty { "login" }
    return (sequenceOf(name) + generateSequence(2) { it + 1 }.map { "$name-$it" }).first { it !in taken }
}

/** "company-vpn" is "Company vpn". */
internal fun credentialTitle(name: String): String =
    name.replace('-', ' ').replace('_', ' ').replaceFirstChar(Char::uppercase)

/** Where it may be typed, whether it has codes, and who may use it. */
internal fun credentialLine(c: JsonObject): String {
    val where = named(strings(c, "apps").map { "the ${appWord(it)} app" } + strings(c, "sites"))
    return listOfNotNull(
            where?.let { "Restricted to $it" } ?: "Not bound to an app or a site",
            "one-time code".takeIf { "totp" in strings(c, "parts") },
            named(strings(c, "agents"))?.let { "used by $it" } ?: "no agent has access",
        )
        .joinToString(" · ")
}

// ---- recipes

/** "book_a_table" is "Book a table". */
internal fun recipeTitle(name: String): String = name.trim().replace('_', ' ').replaceFirstChar(Char::uppercase)

/** "Catchtable on Android · used 4 times, last today 12:31". A server that does not count says only when. */
internal fun recipeLine(r: JsonObject): String {
    val last = r.str("used_at")?.let { dayTime(it).replace("Today", "today").replace("Yesterday", "yesterday") }
    val n = r.int("used")
    val used =
        when {
            n > 0 -> "used ${if (n == 1) "once" else "$n times"}" + last?.let { ", last $it" }.orEmpty()
            last != null -> "last used $last"
            else -> "not used yet"
        }
    return "${r.str("app")?.let(::appWord)} on ${platformWord(r.str("platform"))} · $used"
}

/** What a device is drawn as: Windows reports a battery only when it has one. */
internal enum class Body {
    Monitor,
    Laptop,
    Phone,
    Watch,
}

internal fun body(d: JsonObject) =
    when {
        d.str("platform") == "wear" -> Body.Watch
        d.str("platform") == "android" -> Body.Phone
        d.str("battery") != null -> Body.Laptop
        else -> Body.Monitor
    }

/** The owner carries it: no computer. */
internal fun carried(d: JsonObject) = body(d) == Body.Phone || body(d) == Body.Watch

/**
 * Whether "Delete all health data" stands under [d]: what the owner carries; without any, every device, as the numbers
 * of a removed one stay.
 */
internal fun showsHealth(d: JsonObject, devices: List<JsonObject>) = carried(d) || devices.none(::carried)

internal fun platformWord(platform: String?) =
    when (platform) {
        "android" -> "Android"
        "wear" -> "Watch"
        else -> "Windows"
    }

internal fun online(d: JsonObject) = d.flag("connected")

internal fun stateWord(d: JsonObject) =
    when {
        d.obj("session") != null -> "Clark is using it"
        !online(d) -> "Offline"
        d.str("screen") == "locked" -> "Locked"
        else -> "Online"
    }

internal fun stateColor(d: JsonObject): Color =
    when (stateWord(d)) {
        "Offline" -> C.fg5
        "Locked" -> C.warn
        else -> C.ok
    }

/** The screen as the device last reported it; one that never did is not "Off". */
internal fun screenWord(d: JsonObject): String =
    when (d.str("screen")) {
        "locked" -> "Locked"
        "on" -> "On"
        "off" -> "Off"
        else -> "Unknown"
    }

internal fun networkWord(network: String): String =
    when (network) {
        "wifi" -> "Wi-Fi"
        "cellular" -> "Cellular"
        "ethernet" -> "Ethernet"
        "bluetooth" -> "Bluetooth"
        "none" -> "No network"
        else -> network
    }

/** What became of a session, in words. */
internal fun outcomeWord(s: JsonObject): String =
    when (val o = s.str("outcome")) {
        null -> if (s.str("ended_at") == null) "Running" else "Ended"
        "done" -> "Done"
        "failed",
        "model_failed" -> "Failed"
        "stopped" -> "Stopped"
        "taken_back" -> "Taken back by you"
        "owner_in_use" -> "You were using it"
        "in_use" -> "In use by another task"
        "abandoned" -> "Cut off"
        "idle" -> "Released, no action"
        "offline" -> "Went offline"
        "locked" -> "Device locked"
        "not_worn" -> "Watch not worn"
        "busy" -> "A call or an alarm was on the watch"
        "control_off" -> "Control off"
        "needs_input" -> "Needs you"
        "denied" -> "Not allowed"
        else -> o.replace('_', ' ')
    }

internal fun outcomeColor(s: JsonObject): Color =
    if (outcomeWord(s) in setOf("Failed", "Cut off", "Went offline")) C.danger else C.fg3

/** Under a session's goal: "3 min · Research · 12:31"; what ended it early comes first. */
internal fun sessionLine(s: JsonObject, device: String? = null): String {
    val long = spent(s.str("started_at"), s.str("ended_at"))
    val outcome = outcomeWord(s)
    return listOfNotNull(
            if (outcome == "Done") long else "$outcome after ${long.replaceFirstChar(Char::lowercase)}",
            device,
            s.str("agent") ?: "a removed agent",
            whenWord(s.str("started_at")),
        )
        .joinToString(" · ")
}

/** How long, to the minute: "Under 1 min", "4 min", "1 h 5 min". [end] null: until now. */
@OptIn(ExperimentalTime::class)
internal fun spent(start: String?, end: String?): String {
    val a = runCatching { Instant.parse(start!!) }.getOrNull() ?: return ""
    val m = ((end?.let { runCatching { Instant.parse(it) }.getOrNull() } ?: Clock.System.now()) - a).inWholeMinutes
    return if (m < 1) "Under 1 min" else if (m < 60) "$m min" else "${m / 60} h ${m % 60} min"
}

/** "Today 12:58", "Yesterday 16:30", "Sun, Dec 20 10:40". */
internal fun dayTime(iso: String): String = "${dayLabel(iso)} ${clockTime(iso)}"

/** [dayTime], today's without its day. */
internal fun whenWord(iso: String?): String = iso?.let(::dayTime)?.removePrefix("Today ") ?: "—"

/** The two lines on a device's screen. */
internal fun faceLines(d: JsonObject, now: String? = null): Pair<String, String> {
    val run = d.obj("session")
    val last = d.obj("last")
    return when {
        run != null ->
            run.str("goal").orEmpty() to
                "${run.str("agent") ?: "A removed Agent"} · ${spent(run.str("started_at"), now)}. " +
                    when (body(d)) {
                        Body.Watch -> "Touch the watch to take it back."
                        Body.Phone -> "Press the side key to take it back."
                        else -> "Press Copilot to take it back."
                    }
        !online(d) ->
            "Last seen ${whenWord(d.str("seen_at"))}" to d.str("battery")?.let { "Battery was $it%" }.orEmpty()
        last != null -> last.str("goal").orEmpty() to "${outcomeWord(last)} ${whenWord(last.str("ended_at"))}"
        else -> "Nothing yet" to ""
    }
}

/** Whether it may read where it is. */
private fun locates(d: JsonObject) = "location" in strings(d, "capabilities")

private fun where(d: JsonObject) = d.str("place") ?: "Home".takeIf { "at_home" in strings(d, "state") }

/** "Now", or "Last known" for one offline: only what the device reported. */
internal fun facts(d: JsonObject): List<Pair<String, String>> {
    val on = online(d)
    val computer = !carried(d)
    return listOfNotNull(
        d.str("seen_at")?.takeIf { !on }?.let { "Last seen" to dayTime(it) },
        d.str("front")?.takeIf { on && computer }?.let { "Active app" to appWord(it) },
        where(d)?.let { "Place" to it },
        d.str("worn")?.let { "Worn" to if (it == "true") "Yes" else "No" },
        d.str("battery")?.let { (if (on) "Battery" else "Last battery level") to "$it%" },
        d.str("network")?.takeIf { on }?.let { "Network" to networkWord(it) },
        ("Screen" to screenWord(d)).takeIf { on },
        d.str("owner_until")?.let { "Reserved for you until" to clockTime(it) },
        d.str("input_at")?.takeIf { on && computer }?.let { "Last input" to ago(it) },
        d.str("paired_at")?.let { "Paired" to dayLabel(it).substringAfter(", ") },
    )
}

/** What Clark can do on it, as the device reports it (changed on the device itself). */
internal fun can(d: JsonObject): List<Pair<String, String>> =
    listOfNotNull(
        "Device Use" to if (d.flag("control")) "On" else "Off",
        ("Push notifications" to if (d.flag("fcm")) "On" else "Off").takeIf { carried(d) },
        ("Location" to if (locates(d)) "On" else "Off").takeIf { carried(d) },
    )

/** A row of Places. [home]: the home setting, which a place cannot be, whatever it is called. */
internal data class Spot(val name: String, val fence: JsonObject?, val home: Boolean = false)

/** Home first, then the named places. */
internal fun spots(view: JsonObject): List<Spot> =
    listOf(Spot("Home", view.obj("home"), home = true)) + view.rows("places").map { Spot(it.str("name") ?: "", it) }

internal fun whoIsAt(view: JsonObject, spot: Spot): List<String> =
    view
        .rows("devices")
        .filter { online(it) && if (spot.home) "at_home" in strings(it, "state") else it.str("place") == spot.name }
        .mapNotNull { it.str("name") }

/** Under a set place: who is there; "No device is here" only when one that would know is connected. */
internal fun hereWord(view: JsonObject, spot: Spot): String {
    val here = whoIsAt(view, spot)
    return if (here.isNotEmpty()) "${namesWord(here)} ${if (here.size == 1) "is" else "are"} here"
    else if (view.rows("devices").any { online(it) && locates(it) }) "No device is here" else "Not known who is here"
}

/** "37.39120", as exact as a fence needs: five decimals are about a metre. */
internal fun degrees(value: Double): String {
    val n = (abs(value) * 100_000).roundToLong()
    return (if (value < 0) "-" else "") + "${n / 100_000}.${(n % 100_000).toString().padStart(5, '0')}"
}

internal fun namesWord(names: List<String>) = named(names) ?: "No agent"
