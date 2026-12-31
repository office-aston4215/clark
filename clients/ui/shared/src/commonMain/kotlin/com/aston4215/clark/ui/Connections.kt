package com.aston4215.clark.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshots.SnapshotStateList
import androidx.compose.runtime.snapshots.SnapshotStateMap
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.filterNotNull
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// What the Connections page knows and does, apart from how it looks (ConnectionsScreen, ConnectionPages,
// AddConnection).

// --- a command as one line

/**
 * A command line's words: a quoted part, "..." or '...', keeps its spaces; a backslash is a plain character (Windows
 * paths). Null: a quote is open.
 */
fun commandWords(line: String): List<String>? {
    val words = mutableListOf<String>()
    var word: StringBuilder? = null
    var quote: Char? = null
    for (c in line) when {
        quote != null -> if (c == quote) quote = null else word!!.append(c)
        c == '"' || c == '\'' -> {
            quote = c
            word = word ?: StringBuilder()
        }
        c.isWhitespace() -> {
            word?.let { words += it.toString() }
            word = null
        }
        else -> word = (word ?: StringBuilder()).append(c)
    }
    word?.let { words += it.toString() }
    return if (quote == null) words else null
}

/** The line [commandWords] reads back as the same words. */
fun commandLine(words: List<String>): String =
    words.joinToString(" ") { w ->
        when {
            '"' in w -> w.split('"').joinToString("'\"'") { "\"$it\"" }
            w.isEmpty() || '\'' in w || w.any(Char::isWhitespace) -> "\"$w\""
            else -> w
        }
    }

/** A server's address, or its command with the arguments. */
internal fun whereOf(s: McpServer): String =
    if (s.transport == "http") s.where.orEmpty() else commandLine(listOfNotNull(s.where) + s.args)

/** `mcp.add` and `mcp.edit` arguments for an address or a command line; null when it is empty or a quote is open. */
internal fun whereArgs(web: Boolean, text: String): JsonObject? {
    if (web) return text.trim().takeIf(String::isNotEmpty)?.let { args("http" to it) }
    val words = commandWords(text)?.takeIf { it.isNotEmpty() } ?: return null
    return args("stdio" to words.first(), "args" to JsonArray(words.drop(1).map(::JsonPrimitive)))
}

/**
 * The server is still the one a form added: no tool accepted, and at one of [sent], the form's addresses, commands or
 * local services (Clark made the command of such a one).
 */
internal fun isDraft(s: McpServer, sent: Set<JsonObject>): Boolean =
    s.pinned == 0 &&
        (whereArgs(s.transport == "http", whereOf(s)) in sent ||
            s.service != null && sent.any { it.str("service") == s.service })

// --- the services offered by name

/** An older ui-api tells none: Google has no server, so it is always there. */
private val GOOGLE = Service(id = "google", name = "Google", about = "Gmail, Calendar and Drive", signIn = "google")

internal fun offered(view: ConnectionsView): List<Service> = view.services.ifEmpty { listOf(GOOGLE) }

/** The logo of a service; null: this app has none (a newer Clark offers it). */
internal fun brandOf(service: String?): Brand? =
    Brand.entries.firstOrNull { it.name.equals(service, ignoreCase = true) }

/** A server as the page names it: the service's own name, unless two servers are of that service. */
internal fun titleOf(s: McpServer, view: ConnectionsView): String =
    view.services
        .firstOrNull { it.id == s.service }
        ?.name
        ?.takeIf { view.mcp.count { o -> o.service == s.service } == 1 } ?: s.name

/** The name a service's server is added under: its id, or with a number when that name is taken. */
internal fun freeName(id: String, taken: Collection<String>): String =
    generateSequence(1) { it + 1 }.map { if (it == 1) id else "$id-$it" }.first { it !in taken }

/** The project folder of a local service, as its command names it. */
internal fun folderOf(s: McpServer): String? =
    s.args.getOrNull(s.args.indexOf("--directory") + 1)?.takeIf {
        "--directory" in s.args
    }

/** A service's set-up command for a project folder. */
internal fun setupLine(setup: String, folder: String): String =
    setup.replace("{folder}", commandLine(listOf(folder.trim().trim('"'))))

/** What the owner chose to sign in to a server with. */
internal enum class SignInKind(val label: String) {
    Browser("OAuth in the browser"),
    Token("Access token"),
    Client("OAuth client"),
}

/** Why a typed access token or client cannot be sent; null: it can, or nothing is typed yet. */
internal fun secretProblem(text: String): String? =
    if (text.trim().all { it in '!'..'~' }) null else "Use letters, digits and punctuation only, without spaces"

// --- tools

/** The tools of a finished test that are not as accepted: new, or changed since. */
internal fun toReview(t: JsonObject?): List<JsonObject> =
    t?.rows("tools")?.filter { it.str("state") != "pinned" }.orEmpty()

private val PLAIN_NAME = Regex("[A-Za-z0-9]+([ _./-][A-Za-z0-9]+)*")

/** "create_issue" as "Create issue"; a name with anything unusual in it stays as it is. */
internal fun readableName(name: String): String =
    if (!PLAIN_NAME.matches(name)) name
    else
        name
            .replace(Regex("(?<=[a-z0-9])(?=[A-Z][a-z])"), " ")
            .split(' ', '_', '.', '/', '-')
            .joinToString(" ") { w -> if (w.drop(1).any(Char::isUpperCase)) w else w.lowercase() }
            .replaceFirstChar(Char::uppercase)

/**
 * A tool to review in short: what changed, then the first line of its description. A new one with anything else that
 * its approval covers says so in a line of the page's own, so nothing is approved that the owner was not told of.
 */
internal fun toolLine(tool: JsonObject): String {
    val lines =
        strings(tool, "definition").filter { it.startsWith("Description: ") }.map { it.removePrefix("Description: ") }
    val said = lines.firstOrNull(String::isNotBlank)
    val changed = tool.str("state") == "changed" // its differences stand under it
    val first =
        listOfNotNull(
                strings(tool, "changed")
                    .takeIf { changed && it.isNotEmpty() }
                    ?.let { "Changed: ${it.joinToString(", ")}." },
                said ?: "No description.",
            )
            .joinToString(" ")
    val whole = newLines(tool).let { it.isNullOrEmpty() || it.size == 1 && lines == listOf(said) }
    return if (changed || whole) first else "$first\n$MORE_TEXT"
}

internal const val MORE_TEXT = "More text in Technical details"

/**
 * The tools chosen at first: new ones that their server marks as read-only. One that is changed, destructive or not
 * marked is the owner's to choose.
 */
internal fun suggested(tools: List<JsonObject>): Set<String> =
    tools
        .filter { it.str("state") == "new" && canAccept(it) && it.flag("read_only") && !it.flag("destructive") }
        .map { it.str("name").orEmpty() }
        .toSet()

internal fun approveWord(count: Int) = if (count == 0) "Approve" else "Approve $count"

/** A tool's badges; the first two are the server's own claims. True: it warns. */
internal fun toolBadges(tool: JsonObject): List<Pair<String, Boolean>> =
    listOfNotNull(
        if (tool.flag("read_only")) "Read-only" to false
        else if (tool.flag("destructive")) "Destructive" to true else null,
        if (tool.str("state") == "changed") "Changed" to false else null,
    )

/** The tools as the finished test showed them, name to hash: what `mcp.pin` may accept. */
internal fun seenTools(tools: List<JsonObject>): JsonObject =
    JsonObject(tools.associate { it.str("name").orEmpty() to JsonPrimitive(it.str("hash")) })

private fun firstLine(text: String?) =
    text.orEmpty().lineSequence().map(String::trim).firstOrNull(String::isNotEmpty).orEmpty()

/** The accepted tools: as the last test listed them, else as they were accepted. */
internal fun acceptedTools(s: McpServer, t: JsonObject?): List<McpTool> =
    t?.takeIf { it["tools"] != null }
        ?.rows("tools")
        ?.filter { it.str("state") == "pinned" }
        ?.map { McpTool(toolName(it), firstLine(it.str("now"))) } ?: s.tools

/**
 * The lines that went and that came, in order and as often as they stand; the whole of both when they are equal, or too
 * long to compare.
 */
internal fun changedLines(was: List<String>, now: List<String>): Pair<List<String>, List<String>> {
    val head = was.zip(now).takeWhile { (a, b) -> a == b }.size
    val tail = was.drop(head).asReversed().zip(now.drop(head).asReversed()).takeWhile { (a, b) -> a == b }.size
    val (a, b) = was.subList(head, was.size - tail) to now.subList(head, now.size - tail)
    if (a.isEmpty() && b.isEmpty() || a.size.toLong() * b.size > 1_000_000)
        return was to now // the server decides how long they are
    val same = Array(a.size + 1) { IntArray(b.size + 1) } // the longest common part of a from i and b from j
    for (i in a.indices.reversed()) for (j in b.indices.reversed()) same[i][j] =
        if (a[i] == b[j]) same[i + 1][j + 1] + 1 else maxOf(same[i + 1][j], same[i][j + 1])
    val (gone, came) = mutableListOf<String>() to mutableListOf<String>()
    var i = 0
    var j = 0
    while (i < a.size || j < b.size) when {
        i < a.size && j < b.size && a[i] == b[j] -> {
            i++
            j++
        }
        j == b.size || i < a.size && same[i + 1][j] >= same[i][j + 1] -> gone += a[i++]
        else -> came += b[j++]
    }
    return gone to came
}

/**
 * What to show of a changed tool. [old]: accepted before Clark kept definitions, so [gone] is its description and
 * [came] the whole definition.
 */
internal class ToolChange(val gone: List<String>, val came: List<String>, val old: Boolean)

/** Null: it cannot be shown. */
internal fun changeOf(tool: JsonObject): ToolChange? {
    val now =
        strings(tool, "definition").ifEmpty {
            return null
        }
    val was = strings(tool, "was")
    if (was.isNotEmpty()) return changedLines(was, now).let { (gone, came) -> ToolChange(gone, came, old = false) }
    return tool.str("was")?.let { ToolChange(it.lines().filter(String::isNotEmpty), now, old = true) }
}

private val NO_INPUTS =
    listOf("{}", """{"type": "object"}""", """{"properties": {}, "type": "object"}""").map { "Inputs also: $it" }

/**
 * Everything the owner accepts with a new tool besides its name: its description, then the rest of its definition. The
 * labels go only when there is no rest and the description is ASCII without a ":", so that none of its lines can look
 * like one of the rest. Empty: it has no description and no rest. Null: it cannot be shown.
 */
internal fun newLines(tool: JsonObject): List<String>? {
    val (about, others) =
        strings(tool, "definition")
            .ifEmpty {
                return null
            }
            .partition { it.startsWith("Description: ") }
    val rest = others.filterNot { it.startsWith("Name: ") || it in NO_INPUTS }
    val words = about.map { it.removePrefix("Description: ") }
    return when {
        rest.isNotEmpty() || words.any { line -> line.any { it == ':' || it.code > 127 } } -> about + rest
        words.all(String::isBlank) -> emptyList()
        else -> words
    }
}

/** The owner accepts only what this page can show. */
internal fun canAccept(tool: JsonObject): Boolean =
    when (tool.str("state")) {
        "pinned" -> true
        "new" -> newLines(tool) != null
        else -> changeOf(tool) != null
    }

/** A tool's name in one line with every character in it visible; `name` itself is only the key for `mcp.pin`. */
internal fun toolName(tool: JsonObject): String =
    strings(tool, "definition")
        .filter { it.startsWith("Name: ") }
        .joinToString("\\u{a}") { it.removePrefix("Name: ") }
        .ifEmpty { tool.str("name").orEmpty() }

// --- keys

private val KEY_NAME = Regex("^[A-Za-z_][A-Za-z0-9_]*$") // `connections.ENV_KEY`
internal const val KEY_RULE = "Use letters, digits and _, and do not start with a digit"

/** Why a key cannot have this name; null: it can, or none is typed yet. [others]: the names that are taken. */
internal fun keyProblem(name: String, others: List<String>): String? =
    when (val key = name.trim()) {
        "" -> null
        in others -> "There is a key with this name already"
        else -> if (KEY_NAME.matches(key)) null else KEY_RULE
    }

// --- states: only what the last check said

internal fun accountLook(g: GoogleAccount, waiting: Boolean = false): Look =
    when {
        waiting -> Means.Rest.look("Waiting for the browser")
        g.signIn -> Means.Owner.look("Sign in again")
        g.checkedAt != null -> Means.Live.look("Working · ${shortWhen(g.checkedAt)}", quiet = true)
        else -> Means.Rest.look("Not checked")
    }

/** [declined]: `McpTests.declined`. */
internal fun serverLook(s: McpServer, t: JsonObject?, declined: Set<String> = emptySet()): Look {
    val review = toReview(t).count { declinedKey(s.name, it) !in declined }
    return when {
        !s.enabled -> Means.Off.look("Off", quiet = true)
        t?.flag("browser") == true -> Means.Rest.look("Waiting for the browser")
        t?.flag("testing") == true || (t == null && s.testing) -> Means.Rest.look("Testing…")
        t?.str("sign_in") != null -> Means.Owner.look("Sign-in needed")
        t?.str("failed") != null -> Means.Failed.look("Not responding")
        review > 0 -> Means.Owner.look("${plural(review, "tool")} to review")
        t?.str("at") != null -> Means.Live.look("Tested ${shortWhen(t.str("at").orEmpty())}", quiet = true)
        else -> Means.Rest.look("Not tested")
    }
}

/** For a server that does not answer now; [at] as in [McpTests.answered]. */
internal fun lastAnswer(at: String?): String =
    when (at) {
        null -> "No response since this app opened."
        "" -> "No response since the last change."
        else -> "Last response ${shortWhen(at).let { if (':' in it) "at $it" else it }}."
    }

// --- calls that wait at ui-api

/**
 * The answer of [op], asked again while it says `waiting`, and after a lost connection: a phone's app may sleep behind
 * its browser.
 */
internal suspend fun UiClient.awaited(op: String, args: JsonObject): Outcome {
    while (true) {
        val a = call(op, args)
        if (a.ok && a.data?.flag("waiting") == true) continue
        if (a.ok || a.message != NOT_CONNECTED) return a
        connection.first { it is Connection.Connected }
    }
}

/**
 * The last test of each server in this app run: `{tools, at}`, `{failed}`, `{sign_in}`, or this page's own `{testing}`,
 * `{sign_in, browser}` (the owner is there now) and `{sign_in, unopened}` (no browser came). A newer act on a server
 * ends the older one's wait. A list of tools outlives the page; a failure, which has no time, and what is under way do
 * not.
 */
internal class McpTests(private val client: UiClient, private val scope: CoroutineScope) {
    val results: SnapshotStateMap<String, JsonObject> = mutableStateMapOf()
    /**
     * The tools the owner declined, as `<server> <hash>`: they stay withheld and out of the review, until their
     * definition changes. This device keeps them ([keep]).
     */
    var declined by mutableStateOf(emptySet<String>())
        private set

    private var store: Store? = null
    /** Sign-in windows on the Main PC (`mcp.login`), by server: null while one is open, then "" or why it failed. */
    val logins: SnapshotStateMap<String, String?> = mutableStateMapOf()
    /** When each server last listed its tools; "" since its address, command or keys changed. */
    val answered: SnapshotStateMap<String, String> = mutableStateMapOf()
    /** Servers being tested before they are added, and those being removed again: not in the list. */
    val drafts: SnapshotStateList<String> = mutableStateListOf()
    private val jobs = mutableMapOf<String, Job>()
    private var known = mapOf<String, List<Any?>>()
    private var pages = 0 // two while one fades into the next

    fun enter() {
        pages++
    }

    fun leave() {
        if (--pages > 0) return
        for ((name, t) in results.toMap()) if (t["tools"] == null) stop(name)
    }

    fun keep(store: Store) {
        this.store = store
        declined = store.read(DECLINED)?.lines()?.filter(String::isNotEmpty)?.toSet().orEmpty()
    }

    /** [on] false: they are to review again. */
    fun decline(name: String, tools: List<JsonObject>, on: Boolean = true) {
        val keys = tools.map { declinedKey(name, it) }.toSet()
        declined = if (on) declined + keys else declined - keys
        store?.write(DECLINED, declined.joinToString("\n").ifEmpty { null })
    }

    fun login(name: String) {
        if (name in logins && logins[name] == null) return
        logins[name] = null
        scope.launch {
            val a = client.awaited("mcp.login", args("name" to name))
            logins[name] = if (a.ok) "" else a.message ?: a.code ?: "failed"
        }
    }

    fun test(name: String) = run(name, args("testing" to true), args("name" to name))

    fun signIn(name: String, openUri: (String) -> Unit) {
        val url = results[name]?.str("sign_in") ?: return
        if (runCatching { openUri(url) }.isFailure) {
            results[name] = args("sign_in" to url, "unopened" to true)
            return
        }
        run(name, args("sign_in" to url, "browser" to true), args("name" to name, "signing" to true))
    }

    /** Stops waiting for the browser; the sign-in can still be finished there. */
    fun cancel(name: String) {
        jobs.remove(name)?.cancel()
        results[name] = args("sign_in" to results[name]?.str("sign_in"))
    }

    fun stop(name: String) {
        jobs.remove(name)?.cancel()
        results.remove(name)
    }

    /**
     * The view shows [servers]: what a test said of one that is gone, or was changed here or on another device, is
     * forgotten.
     */
    fun seen(servers: List<McpServer>) {
        val now = servers.associate { it.name to listOf(it.transport, it.where, it.args, it.envKeys) }
        for ((name, was) in known) if (now[name] != was && name !in drafts) { // a draft's form knows what it tested
            stop(name)
            if (name !in now) answered.remove(name) else if (name in answered) answered[name] = ""
        }
        known = now
    }

    /** The owner accepted [tools] (name to hash): what the test said of the others stands. */
    fun accepted(name: String, tools: JsonObject) {
        val t = results[name]?.takeIf { it["tools"] != null } ?: return
        results[name] =
            JsonObject(
                t +
                    ("tools" to
                        JsonArray(
                            t.rows("tools").map {
                                if (it.str("hash") != null && it.str("hash") == tools.str(it.str("name").orEmpty()))
                                    JsonObject(it + ("state" to JsonPrimitive("pinned")))
                                else it
                            }
                        ))
            )
    }

    /**
     * Removes the draft [name], also when its page is gone and as soon as there is a connection. Time may have passed:
     * it goes only while Clark still has it as one of [sent] (its addresses or commands) with no tool accepted.
     */
    fun drop(name: String, sent: Set<JsonObject>) {
        stop(name)
        answered.remove(name)
        scope.launch {
            do {
                client.connection.first { it is Connection.Connected }
                val flow = client.watch("connections") // a new watch: what Clark has now
                val view =
                    try {
                        flow.filterNotNull().first()
                    } finally {
                        client.unwatch(flow)
                    }
                val mine = decoded<ConnectionsView>(view)?.mcp?.any { it.name == name && isDraft(it, sent) }
            } while (mine == true && client.call("mcp.rm", args("name" to name)).message == NOT_CONNECTED)
            drafts -= name
        }
    }

    private fun run(name: String, meanwhile: JsonObject, args: JsonObject) {
        if (pages == 0) return
        jobs.remove(name)?.cancel()
        results[name] = meanwhile
        jobs[name] = scope.launch {
            val a = client.awaited("mcp.test", args)
            a.data?.str("at")?.let { answered[name] = it }
            results[name] = if (a.ok) a.data ?: EMPTY else args("failed" to (a.message ?: a.code))
        }
    }

    companion object {
        private val all = mutableMapOf<UiClient, McpTests>()

        /** The one of [client], for as long as the process lives. */
        fun of(client: UiClient): McpTests =
            all.getOrPut(client) { McpTests(client, CoroutineScope(SupervisorJob() + Dispatchers.Main)) }
    }
}

private const val DECLINED = "mcp.declined"

internal fun declinedKey(server: String, tool: JsonObject) = "$server ${tool.str("hash")}"

internal const val NOT_OPENED = "The browser did not open."

/** A Google sign-in under way in this device's browser; one at a time. */
internal class GoogleSignIn(
    private val client: UiClient,
    private val scope: CoroutineScope,
    private val openUri: (String) -> Unit,
) {
    /** The account it is for, "" for a new one; null: none runs. */
    var account by mutableStateOf<String?>(null)
        private set

    /** Whose sign-in failed (as [account]), and why. */
    private var problem by mutableStateOf<Pair<String, String>?>(null)
    private var job: Job? = null

    fun problemOf(account: String?): String? = problem?.takeIf { it.first == account }?.second

    /** The owner leaves the page of [account], and has read why. */
    fun read(account: String?) {
        if (problem?.first == account) problem = null
    }

    /** [pubsub], [fcm]: this account takes over new mail, or the phone's notifications. */
    fun start(email: String? = null, pubsub: Boolean = false, fcm: Boolean = false, done: (String) -> Unit = {}) {
        job?.cancel()
        val who = email.orEmpty()
        account = who
        problem = null
        job = scope.launch {
            val a = client.call("google.connect", args("account" to email, "pubsub" to pubsub, "fcm" to fcm))
            val opened = runCatching { a.data?.str("url")?.let(openUri) }.isSuccess
            val end = if (a.ok && opened) client.awaited("google.wait", args("state" to a.data?.str("state"))) else a
            account = null
            if (!opened) problem = who to NOT_OPENED
            else if (!end.ok) problem = who to (end.message ?: end.code ?: "failed")
            else end.data?.str("email")?.let(done)
        }
    }

    fun cancel() {
        job?.cancel()
        account = null
    }
}

/** Where the owner is on the page: an answer that comes after they went on does not move them. */
internal class Way(open: String?) {
    var picked by mutableStateOf(open)
        private set

    private var moves = 0

    fun go(key: String?) {
        moves++
        picked = key
    }

    /** Another form on the same page. */
    fun moved() {
        moves++
    }

    /** A [go] for an act that begins now. */
    fun later(): (String?) -> Unit {
        val then = moves
        return { if (moves == then) go(it) }
    }
}
