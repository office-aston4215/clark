package com.aston4215.clark.ui

import java.time.Instant
import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// A trigger's spec (core: trigger/store.py) as its form holds it and as a line says it. No drawing here.

/** What "Add trigger" offers. Location is a form of its own; the server keeps it as a device trigger. */
internal enum class TriggerKind(val kind: String, val title: String, val sub: String, val icon: Glyph) {
    Schedule("schedule", "Schedule", "Daily, weekly, monthly or once", I.clock),
    Mail("gmail", "New email", "From anyone or chosen senders", I.mail),
    Calendar("calendar", "Calendar event", "Before the start, or on a change", I.calendar),
    Location("device", "Location", "Arrival at or departure from a place", I.pin),
    Device("device", "Device state", "Battery, lock, network and more", I.phone),
    Notification("notification", "App notification", "From one app or any app", I.bell),
    File("file_watch", "New file", "In a folder on the Main PC", I.file),
    Health("health", "Health metric", "Heart rate, sleep, steps and more", I.heart),
    Monitor("monitor", "Monitor", "A change in a connected service", I.eye),
    Manual("manual", "Manual", "Runs only when you start it", I.press),
    Webhook("webhook", "Webhook", "An HTTP request from another service", I.connections),
}

/** The form a stored trigger opens in. */
internal fun formOf(kind: String?, spec: JsonObject): TriggerKind? =
    if (kind == "device") if (isLocation(spec)) TriggerKind.Location else TriggerKind.Device
    else TriggerKind.entries.firstOrNull { it.kind == kind }

/** A place, or being at home as one: both are "where the owner is". */
private fun isLocation(spec: JsonObject) =
    spec.str("field") == "place" || (spec.str("field") == "at_home" && "value" in spec)

// --- schedules

internal enum class Often(val label: String) {
    Daily("Every day"),
    Weekdays("Weekdays"),
    Days("Chosen days"),
    Monthly("Monthly"),
    Hours("Every N hours"),
    Minutes("Every N minutes"),
    Once("Once"),
}

/**
 * What the form's controls say of a repeating schedule. [times] are "HH:mm"; [days] cron's numbers, Sunday 0; [every]
 * hours or minutes; [minute] the minute of the hour an hourly one runs at.
 */
internal data class Plan(
    val often: Often,
    val times: List<String> = listOf("09:00"),
    val days: Set<Int> = emptySet(),
    val monthDay: Int = 1,
    val every: Int = 1,
    val minute: Int = 0,
)

private val WORKDAYS = (1..5).toSet()

/** [plan] as cron; null while something is missing, or when cron has no single line for its times. */
internal fun cronOf(plan: Plan): String? {
    if (plan.often == Often.Hours)
        return if (plan.every !in 1..23 || plan.minute !in 0..59) null
        else "${plan.minute} ${if (plan.every == 1) "*" else "*/${plan.every}"} * * *"
    if (plan.often == Often.Minutes)
        return if (plan.every !in 1..59) null else "${if (plan.every == 1) "*" else "*/${plan.every}"} * * * *"
    val times = plan.times.map { clockParts(it) ?: return null }.toSet()
    val hours = times.map { it.first }.toSortedSet()
    val minutes = times.map { it.second }.toSortedSet()
    // cron runs at every hour of its list and every minute of its list: 9:00 and 18:30 would also run at 9:30
    if (times.isEmpty() || times.size != hours.size * minutes.size) return null
    val (month, week) =
        when (plan.often) {
            Often.Daily -> "*" to "*"
            Often.Weekdays -> "*" to "1-5"
            Often.Days ->
                "*" to
                    plan.days.sorted().joinToString(",").ifEmpty {
                        return null
                    }
            Often.Monthly -> if (plan.monthDay in 1..31) "${plan.monthDay}" to "*" else return null
            else -> return null
        }
    return "${minutes.joinToString(",")} ${hours.joinToString(",")} $month * $week"
}

/** A cron field as its numbers ("1-3,5"); null when it is anything else. */
private fun numbers(field: String, range: IntRange): Set<Int>? =
    field
        .split(",")
        .flatMap { part ->
            val ends = part.split("-").map { it.takeIf { d -> d.isNotEmpty() && d.all(Char::isDigit) }?.toIntOrNull() }
            val (a, b) = ends.first() to ends.last()
            if (ends.size > 2 || a == null || b == null || a > b || a !in range || b !in range) return null
            a..b
        }
        .toSet()

/** The controls that say the same as [cron]; null when none do, and the form then keeps it as text. */
internal fun planOf(cron: String): Plan? {
    val f = cron.trim().split(Regex("\\s+"))
    if (f.size != 5 || f[3] != "*") return null
    fun step(field: String, range: IntRange) =
        if (field == "*") 1
        else Regex("""\*/(\d{1,2})""").matchEntire(field)?.groupValues?.get(1)?.toInt()?.takeIf { it in range }
    val always = f[2] == "*" && f[4] == "*"
    if (always && f[1] == "*")
        step(f[0], 1..59)?.let {
            return Plan(Often.Minutes, every = it)
        }
    val minutes = numbers(f[0], 0..59) ?: return null
    if (always)
        step(f[1], 1..23)?.let { n ->
            return minutes.singleOrNull()?.let { Plan(Often.Hours, every = n, minute = it) }
        }
    val hours = numbers(f[1], 0..23) ?: return null
    val times = hours.sorted().flatMap { h -> minutes.sorted().map { clock(h, it) } }
    if (f[2] != "*")
        return if (f[4] != "*") null // cron then runs on either day: no control says that
        else numbers(f[2], 1..31)?.singleOrNull()?.let { Plan(Often.Monthly, times, monthDay = it) }
    if (f[4] == "*") return Plan(Often.Daily, times)
    val days = numbers(f[4], 0..7)?.map { it % 7 }?.toSet() ?: return null
    return when (days.size) {
        7 -> Plan(Often.Daily, times)
        else -> if (days == WORKDAYS) Plan(Often.Weekdays, times) else Plan(Often.Days, times, days)
    }
}

private fun clock(h: Int, m: Int) = "${"$h".padStart(2, '0')}:${"$m".padStart(2, '0')}"

internal val DAY_NAMES = listOf("Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday")

private fun listed(words: List<String>) =
    if (words.size < 2) words.joinToString() else "${words.dropLast(1).joinToString(", ")} and ${words.last()}"

private fun ordinal(n: Int) =
    "$n" + if (n in 11..13) "th" else listOf("th", "st", "nd", "rd").getOrElse(n % 10) { "th" }

/** "Every day at 09:00"; a cron the form has no controls for keeps its own text. */
internal fun cronWords(cron: String?, at: String? = null, zone: String? = null): String {
    if (at != null) return "Once, ${nextWhen(at, zone)}"
    val p = planOf(cron.orEmpty()) ?: return "Schedule $cron"
    val times = listed(p.times)
    return when (p.often) {
        Often.Daily -> "Every day at $times"
        Often.Weekdays -> "Weekdays at $times"
        Often.Days -> "Every ${listed(p.days.sortedBy { (it + 6) % 7 }.map(DAY_NAMES::get))} at $times"
        Often.Monthly -> "Monthly on the ${ordinal(p.monthDay)} at $times"
        Often.Hours ->
            (if (p.every == 1) "Every hour" else "Every ${p.every} hours") +
                if (p.minute == 0) "" else " at minute ${p.minute}"
        else -> if (p.every == 1) "Every minute" else "Every ${p.every} minutes"
    }
}

private fun zoneOf(name: String?) = name?.let { runCatching { ZoneId.of(it) }.getOrNull() }

/** "Seoul time" */
internal fun zoneWords(zone: String): String = "${zone.substringAfterLast('/').replace('_', ' ')} time"

/** A schedule's next time: in its own [zone] when it names one (the line says which), else in the device's. */
internal fun nextWhen(iso: String, zone: String? = null, now: Instant = Instant.now()): String {
    val own = zoneOf(zone)
    val at =
        own?.let { runCatching { OffsetDateTime.parse(iso).atZoneSameInstant(it) }.getOrNull() }
            ?: return "${dayLabel(iso).let { if (it == "Today") "today" else it }} ${clockTime(iso)}"
    val day =
        if (at.toLocalDate() == now.atZone(own).toLocalDate()) "today"
        else DateTimeFormatter.ofPattern("EEE, MMM d", Locale.US).format(at)
    return "$day ${DateTimeFormatter.ofPattern("HH:mm").format(at)}"
}

/** A one-time schedule's date and time of day in its [zone], as the form shows them. */
internal fun onceParts(at: String, zone: String?): Pair<String, String>? = runCatching {
    val local =
        OffsetDateTime.parse(at).let { t -> zoneOf(zone)?.let { t.atZoneSameInstant(it) } ?: t.toZonedDateTime() }
    "${local.toLocalDate()}" to clock(local.hour, local.minute)
}
    .getOrNull()

/** "2026-12-30" and "09:00" as the server reads them, in the schedule's own zone; null when either is not one. */
internal fun onceAt(date: String, time: String?): String? = runCatching {
    LocalDate.parse(date.trim())
}
    .getOrNull()
    ?.let { day -> clockParts(time)?.let { "${day}T$time" } }

/** Tomorrow in [zone], as a date field holds it. */
internal fun tomorrow(zone: String?): String =
    LocalDate.now(zoneOf(zone) ?: ZoneId.systemDefault()).plusDays(1).toString()

// --- files

/** The file types offered, and their patterns. */
internal enum class FileType(val label: String, val globs: List<String>) {
    Pdf("PDF", listOf("*.pdf")),
    Documents("Documents", listOf("*.doc", "*.docx", "*.hwp", "*.hwpx", "*.txt", "*.md")),
    Pictures("Pictures", listOf("*.jpg", "*.jpeg", "*.png", "*.gif", "*.webp", "*.heic")),
    Sheets("Spreadsheets", listOf("*.xls", "*.xlsx", "*.csv")),
}

/** No type chosen is any file. */
internal fun globOf(types: Set<FileType>): String =
    FileType.entries.filter { it in types }.flatMap { it.globs }.joinToString("|").ifEmpty { "*" }

/** The types [glob] stands for; null when it is a pattern of the owner's own. */
internal fun typesOf(glob: String): Set<FileType>? {
    if (glob == "*") return emptySet()
    val parts = glob.split("|").toSet()
    val types = FileType.entries.filter { parts.containsAll(it.globs) }.toSet()
    return types.takeIf { it.flatMap(FileType::globs).toSet() == parts }
}

/** Whether [folder] is one of [allowed] or lies in one, as Windows compares names. The server decides. */
internal fun insideAny(folder: String, allowed: List<String>): Boolean {
    fun plain(p: String) = p.trim().replace('/', '\\').trimEnd('\\').lowercase()
    val at = plain(folder)
    return allowed.any { plain(it).let { a -> at == a || at.startsWith("$a\\") } }
}

// --- device state

/** A device field the form offers: its name, and for a yes-or-no one what each side is called. */
internal enum class DeviceField(val key: String, val label: String, val yes: String = "", val no: String = "") {
    Battery("battery", "Battery"),
    Locked("locked", "Lock", "Locked", "Unlocked"),
    Screen("screen_on", "Screen", "Screen on", "Screen off"),
    Use("in_use", "In use", "In use", "Not in use"),
    App("foreground_app", "App in front"),
    Network("network", "Network"),
    Earphones("earphones", "Earphones", "Earphones connected", "Earphones disconnected"),
    Home("at_home", "At home", "At home", "Away from home"),
    Worn("worn", "Watch worn", "Watch put on", "Watch taken off"),
    Control("control", "Device use", "Device use allowed", "Device use off"),
    Unlock("unlock", "Remote unlock"),
}

internal val NETWORKS =
    listOf(
        "wifi" to "Wi-Fi",
        "cellular" to "Cellular",
        "ethernet" to "Ethernet",
        "bluetooth" to "Bluetooth",
        "none" to "Offline",
    )
internal val UNLOCKS = listOf("ready" to "Ready", "paused" to "Paused", "none" to "Not set up")

// --- health

internal enum class Metric(val key: String, val label: String, val unit: String) {
    HeartRate("heart_rate", "Heart rate", "bpm"),
    BloodOxygen("blood_oxygen", "Blood oxygen", "%"),
    BloodPressure("blood_pressure", "Blood pressure", "mmHg"),
    Steps("steps", "Steps", "steps"),
    Sleep("sleep", "Sleep", ""),
}

/** "120" and "92.5" as the numbers they are; null when it is none above 0. */
internal fun positive(text: String): JsonPrimitive? =
    text
        .toDoubleOrNull()
        ?.takeIf { it > 0 && it.isFinite() }
        ?.let {
            if (it % 1.0 == 0.0 && it < 1e15) JsonPrimitive(it.toLong()) else JsonPrimitive(it)
        }

// --- sentences

/** A length in its largest whole unit: 300 is "5 minutes". */
internal fun spanWords(seconds: Int): String {
    val (n, unit) = spanOf(seconds, TimeUnit.entries)
    return plural(n, unit.label.dropLast(1))
}

internal fun calendarChanges(spec: JsonObject): List<String> =
    if ("on" in spec) strings(spec, "on") else listOf("created", "changed", "cancelled")

private val CHANGE_WORDS =
    mapOf("created" to "added", "changed" to "changed", "cancelled" to "cancelled", "removed" to "deleted")

private fun either(words: List<String>) =
    if (words.size < 2) words.joinToString() else "${words.dropLast(1).joinToString(", ")} or ${words.last()}"

/** Gmail's own labels; the rest are the owner's, which only their id names here. */
internal val GMAIL_LABELS = listOf("INBOX" to "Inbox", "IMPORTANT" to "Important", "STARRED" to "Starred")

private fun deviceTitle(s: JsonObject): String {
    val field = DeviceField.entries.firstOrNull { it.key == s.str("field") }
    val value = s.str("value")
    return when (field) {
        null -> s.str("field").orEmpty().replace('_', ' ').ifEmpty { "Device state" }
        DeviceField.Battery -> s.str("below")?.let { "Battery below $it%" } ?: "Battery above ${s.str("above")}%"
        DeviceField.App -> if (value == null) "Any app change" else "App in front: $value"
        DeviceField.Network -> "Network: ${NETWORKS.firstOrNull { it.first == value }?.second ?: value}"
        DeviceField.Unlock ->
            if (value == null) "Any remote unlock change"
            else "Remote unlock: ${UNLOCKS.firstOrNull { it.first == value }?.second?.lowercase() ?: value}"
        else ->
            if (value == null) "${field.yes} or ${field.no.lowercase()}"
            else if (value == "true") field.yes else field.no
    }
}

/**
 * What starts the work, and the line under it. [devices] names the devices by id. A form shows the same words for what
 * it is about to save.
 */
internal fun specWords(kind: String?, s: JsonObject, devices: Map<String, String> = emptyMap()): Pair<String, String> {
    fun v(k: String) = s.str(k).orEmpty()
    val device = s.str("device")?.let { devices[it] ?: "One device" } ?: "Any device"
    return when (kind) {
        "gmail" -> {
            val label = v("label").ifEmpty { "INBOX" }
            val known = GMAIL_LABELS.firstOrNull { it.first == label }?.second
            val from = strings(s, "from")
            (if (from.isEmpty()) "New email" else "New email from ${either(from)}") to
                "${known ?: if (label.startsWith("Label_")) "One label" else label} of ${v("account")}"
        }
        "schedule" ->
            cronWords(s.str("cron"), s.str("at"), s.str("timezone")) to (s.str("timezone")?.let(::zoneWords).orEmpty())
        "calendar" -> {
            val before = (s["before_minutes"] as? JsonArray).orEmpty().mapNotNull { it.toString().toDoubleOrNull() }
            val changes = calendarChanges(s).mapNotNull(CHANGE_WORDS::get)
            listOfNotNull(
                    "${either(before.sorted().map { spanWords((it * 60).toInt()) })} before an event"
                        .takeIf {
                            before.isNotEmpty()
                        },
                    "event ${either(changes)}".takeIf { changes.isNotEmpty() },
                )
                .joinToString(", or ")
                .replaceFirstChar(Char::uppercase) to
                "${if (v("calendar") in listOf("", "primary")) "Main calendar" else "A calendar"} of ${v("account")}"
        }
        "device" ->
            if (isLocation(s)) {
                val enter = if (v("field") == "place") v("on") == "enter" else s.flag("value")
                val place = if (v("field") == "place") v("value") else "Home"
                val hours = strings(s, "between")
                "${if (enter) "Arrival at" else "Departure from"} $place" to
                    listOfNotNull(
                            if (hours.size == 2) "Between ${hours[0]} and ${hours[1]}" else "Any time",
                            s.str("timezone")?.let(::zoneWords),
                            s.str("device")?.let { device },
                        )
                        .joinToString(", ")
            } else deviceTitle(s) to device + if (v("field") == "battery") ". Runs once per crossing." else ""
        "notification" -> (if (v("app") == "*") "Notification from any app" else "Notification from ${v("app")}") to ""
        "file_watch" -> {
            val on = if ("on" in s) strings(s, "on") else listOf("created", "changed", "removed")
            val glob = v("glob").ifEmpty { "*" }
            val types = typesOf(glob)
            "File ${either(on.mapNotNull(CHANGE_WORDS::get))} in ${v("folder").trimEnd('\\', '/').substringAfterLast('\\').substringAfterLast('/')}" to
                listOf(
                        when {
                            types == null -> glob
                            types.isEmpty() -> "Any file"
                            else -> types.joinToString(", ") { it.label }
                        },
                        v("folder"),
                    )
                    .joinToString(" · ")
        }
        "health" -> {
            val m = Metric.entries.firstOrNull { it.key == s.str("kind") }
            if (m == Metric.Sleep) (if (v("value") == "asleep") "Asleep" else "Awake") to "Sleep"
            else {
                val side = if ("above" in s) "above" else "below"
                val unit = m?.unit.orEmpty().let { if (it == "%") "%" else if (m == Metric.Steps) "" else " $it" }
                val span = s.str("for_minutes")?.let { " for $it minutes" }.orEmpty()
                "${m?.label ?: v("kind")} $side ${v(side)}$unit$span" to
                    if (m == Metric.Steps) "Runs once a day" else "Runs once per crossing"
            }
        }
        "monitor" ->
            "Change in ${v("server")}" to
                "${v("tool")}, checked every ${spanWords((s.num("every") ?: 60.0).toInt().coerceAtLeast(1))}"
        "manual" -> "Manual" to "Runs only when you start it"
        "webhook" -> "Webhook" to if (v("auth") == "token") "Token in a header" else "Signed requests"
        else -> kind.orEmpty() to ""
    }
}

/** A stored trigger's name and the line under it: its problem, or what it reads and when it runs next or ran last. */
internal fun triggerWords(t: JsonObject, devices: Map<String, String> = emptyMap()): Pair<String, String> {
    val spec = t.obj("spec") ?: EMPTY
    val (title, detail) = specWords(t.str("kind"), spec, devices)
    val zone = spec.str("timezone")
    val time =
        if (!t.flag("enabled")) "Off"
        else t.str("next")?.let { "Next: ${nextWhen(it, zone)}" } ?: t.str("last")?.let { "Last: ${shortWhen(it)}" }
    val parts =
        listOf(
            time.takeIf { t.str("kind") == "schedule" },
            detail.ifEmpty { null },
            time.takeIf { t.str("kind") != "schedule" },
        )
    return title to (parts + t.str("by")?.let { "by $it" }).filterNotNull().distinct().joinToString(" · ")
}

/** How a webhook's sender uses the secret (trigger/hooks.py). */
internal fun secretText(auth: String?): String =
    if (auth == "token") "Its sender puts this secret in the header X-Clark-Token."
    else
        "Its sender signs each body with this secret: the header X-Clark-Signature is sha256= and the HMAC-SHA256 in hex."
