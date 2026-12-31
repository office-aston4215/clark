package com.aston4215.clark.ui.desktop

import com.aston4215.clark.ui.EMPTY
import com.aston4215.clark.ui.jsonObject
import com.aston4215.clark.ui.mainHost
import com.aston4215.clark.ui.str
import java.awt.Toolkit
import java.awt.datatransfer.StringSelection
import java.io.File
import kotlin.time.Duration
import kotlin.time.Duration.Companion.minutes
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

/**
 * Where Clark is on this computer: the workspace tree `root` (REPO_ROOT), uv, and the environment's Python. Installed:
 * both are in the app's resources. From a checkout (`scripts\ui-demo.cmd`): CLARK_ROOT, and uv on PATH.
 */
class Installation(val root: File, val uv: String, val installed: Boolean) {
    val python = File(root, ".venv\\Scripts\\python.exe")

    companion object {
        fun find(): Installation {
            System.getenv("CLARK_ROOT")?.let {
                return Installation(File(it), "uv", installed = false)
            }
            val resources =
                File(
                    System.getProperty("compose.application.resources.dir") ?: error("no CLARK_ROOT and not installed")
                )
            val own = Installation(File(resources, "clark"), File(resources, "uv.exe").path, installed = true)
            if (own.python.isFile) return own
            // Set up from a checkout before the app was installed: Clark here is that checkout's environment.
            return checkoutRoot(own.root)
                ?.let { Installation(File(it), own.uv, installed = false) }
                ?.takeIf { it.python.isFile } ?: own
        }
    }
}

/**
 * Writes [dir] as config.json's `data_dir`, keeping its other fields: before any Clark module starts. One written
 * already stays, because the data is there. "Remove everything" deletes this folder, so one with other files in it is
 * refused; Clark's home, what an uninstall left and the data of the [checkout] taken over are its own.
 */
fun writeDataDir(dir: String, place: Place, checkout: String? = null) {
    val config = place.config()
    if ("data_dir" in config) return
    val folder = File(dir)
    val own =
        folder.normalize().startsWith(place.home.normalize()) ||
            checkout != null && folder.normalize() == File(checkout, "data").normalize()
    if (!own && folder.list().orEmpty().any { it != DATA_MARK && it != "backups" } && !File(folder, DATA_MARK).isFile)
        throw StepFailed("The data folder $dir has other files in it. Go back and choose an empty or new folder.")
    folder.mkdirs()
    File(folder, DATA_MARK).createNewFile()
    place.home.mkdirs()
    File(place.home, "config.json")
        .writeText(
            Json.encodeToString(JsonObject.serializer(), JsonObject(config + ("data_dir" to JsonPrimitive(dir))))
        )
}

/** The working folder of the `Clark Supervisor` task when it is not this tree: an installation made from a checkout. */
fun checkoutRoot(root: File): String? = runCatching {
    powershell(
            "(Get-ScheduledTask -TaskName 'Clark Supervisor' -ErrorAction SilentlyContinue).Actions[0].WorkingDirectory"
        )
        .second
}
    .getOrNull()
    ?.takeIf { it.isNotEmpty() && !it.equals(root.path, ignoreCase = true) && File(it, "data").isDirectory }

/** A setup line: a JSON line of `python -m clark.setup` (`log`, `step`, `error`, `done`) or a tool's own output. */
fun setupLine(line: String): Pair<String, Boolean?> {
    val o = jsonObject(line) ?: return line to null
    o.str("error")?.let {
        return "Failed: $it" to false
    }
    if (o.containsKey("done")) return (o.str("next") ?: "Done.") to true
    o.str("step")?.let {
        return "[${o["i"]}/${o["n"]}] $it" to null
    }
    return (o.str("log") ?: line) to null
}

/** Runs a command in the workspace, feeding `input` on stdin and each output line to `out`; true when it exits 0. */
suspend fun runStep(dir: File, command: List<String>, input: JsonElement? = null, out: (String) -> Unit): Boolean =
    withContext(Dispatchers.IO) {
        val p = ProcessBuilder(command).directory(dir).redirectErrorStream(true).start()
        p.outputStream.use { if (input != null) it.write(input.toString().toByteArray()) }
        p.inputStream.bufferedReader().forEachLine(out)
        p.waitFor() == 0
    }

/**
 * Runs one setup command; null when it is done, else why not: its `error` line and the last line a tool (Docker, npx,
 * uv) wrote itself. A command that cannot start fails the same way.
 */
suspend fun runSetup(dir: File, command: List<String>, input: JsonElement? = null, out: (String) -> Unit): String? {
    var said: String? = null
    var tool = ""
    val done =
        try {
            runStep(dir, command, input) { line ->
                val (shown, result) = setupLine(line)
                if (result == false) said = shown
                else if (line.isNotBlank() && !line.startsWith("{")) tool = line.trim()
                out(line)
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            return "Failed: ${e.message}"
        }
    val error = said
    return when {
        error != null -> listOf(error, tool).filter { it.isNotEmpty() }.joinToString("\n")
        done -> null
        else -> "Failed: ${tool.ifEmpty { "the command ended without a word" }}"
    }
}

private fun text(value: String): JsonElement = if (value.isBlank()) JsonNull else JsonPrimitive(value.trim())

/** Which setup screens a run shows: the installer's card everything but the sign-in, the app the sign-in. */
enum class Part {
    Installer,
    App,
}

/** The Main PC's address in this computer's device.json ([linked]), when it goes over the internet; null otherwise. */
fun linkUrl(linked: File): String? =
    generateSequence(0) { it + 1 }
        .take(if (linked.isFile) 5 else 0) // the sign-in may be writing it: half a file names no Main PC
        .firstNotNullOfOrNull { n ->
            if (n > 0) Thread.sleep(20)
            runCatching { jsonObject(linked.readText()) }.getOrNull()
        }
        ?.str("url")
        ?.takeIf {
            it.startsWith("wss://") && mainHost(it) != null
        }

/** The role the installer's setup chose (`main` or `device`), read by the app for its sign-in and by an update. */
fun roleFile(place: Place = Place()): File = File(place.home, "role")

/** There from the sign-in until Clark runs with its address: the next start of the app goes on from there. */
fun addressPending(place: Place = Place()): File = File(place.home, "address-pending")

/**
 * Runs the setup screens on [s]: each step's commands, Back and Run again. [finished]: the installer's last step is
 * done (its role is written). [waits]: before each new try of [resume]. [run]: runs one command ([runSetup]).
 */
class SetupDriver(
    private val install: Installation,
    val s: SetupState,
    private val scope: CoroutineScope,
    private val place: Place = Place(),
    private val finished: () -> Unit = {},
    waits: List<Duration> = listOf(1, 2, 4, 8).map { it.minutes },
    private val run: suspend (File, List<String>, JsonElement?, (String) -> Unit) -> String? = ::runSetup,
) {
    /** Clark runs here already and only its address is missing ([resume]). */
    private var resumed = false
    private val triesLeft = waits.toMutableList()
    private var again: (() -> Unit)? = null

    private fun appendLog(line: String) {
        runCatching { place.log.apply { parentFile.mkdirs() }.appendText(line + "\n") }
    }

    private fun python(vararg args: String) = listOf(install.python.path, *args)

    /** What is in place already: the checkout to take over, the installer's role. */
    suspend fun prepare() {
        if (s.part == Part.App) {
            val (role, known) =
                withContext(Dispatchers.IO) {
                    runCatching { roleFile(place).readText().trim() }.getOrNull() to
                        linkUrl(File(place.home, "device.json"))
                }
            if (role == "device") {
                s.choice = "device"
                // Signed in before: its Main PC is known, and the sign-in shows the address.
                if (known != null) s.url = known else s.step = Step.Connect
            } else if (addressPending(place).isFile && File(place.home, "device.json").isFile) {
                s.step = Step.Address
                address(move = false)
            }
            s.checked = true
        } else {
            withContext(Dispatchers.IO) {
                s.checkout = checkoutRoot(install.root)
                s.stored = runCatching { storedKeys() }.getOrNull()
                s.fill(runCatching { place.config() }.getOrDefault(EMPTY), File(place.home, "data"))
            }
            if (!install.installed) s.dataDir = null // a checkout keeps its own data folder
            s.checked = true
        }
    }

    /** When the running commands began. */
    private var began = 0L

    /** Ends the running commands with their cause; "Run again" starts them once more. */
    private fun stop(problem: String) {
        if (s.step == Step.Install) s.works.lastOrNull()?.failed = true
        s.problem = problem
        s.last = problem // the failed page's box: the cause, not a JSON line
        "Stopped. Fix what it says and press the button again: every step is safe to run again."
            .let {
                s.log.add(it)
                appendLog(it)
            }
        s.failed = true
        s.spent += System.currentTimeMillis() - began
        s.busy = false
    }

    /** What a failed command does instead of stopping: unseen it waits for the network; without a session it asks. */
    private fun goesOn(problem: String): Boolean {
        s.problem = problem
        val wait = if (resumed && !s.otherMainPc && !s.signedOut) triesLeft.removeFirstOrNull() else null
        val signIn = !resumed && s.step == Step.Address && s.signedOut
        if (wait == null && !signIn) return false
        s.busy = false
        s.problem = null
        if (signIn) s.step = Step.SignIn
        if (wait != null)
            scope.launch {
                delay(wait)
                again?.invoke()
            }
        return true
    }

    /** Runs [work] in order (a row label for a command that writes no `step` lines); [then] when every one succeeds. */
    private fun steps(
        vararg work: Triple<String?, List<String>, JsonElement?>,
        before: () -> Unit = {},
        then: () -> Unit,
    ) {
        again = { steps(*work, before = before, then = then) }
        if (s.busy) return // a second press before the first run started
        s.busy = true
        scope.launch {
            began = System.currentTimeMillis()
            s.failed = false
            s.problem = null
            try {
                withContext(Dispatchers.IO) { before() }
            } catch (e: Exception) {
                stop("Failed: ${e.message}")
                return@launch
            }
            for ((row, command, input) in work) {
                if (row != null) s.works.add(Work(row))
                val problem =
                    run(install.root, command, input) { line ->
                        s.line(line)
                        appendLog(line)
                    }
                if (problem != null) {
                    if (!goesOn(problem)) stop(problem)
                    return@launch
                }
                s.close()
            }
            s.spent += System.currentTimeMillis() - began
            s.busy = false
            then()
        }
    }

    private fun install() {
        s.works.clear()
        s.stepOf = null
        s.finished = false
        s.last = ""
        val done = { s.finished = true }
        // A device takes no folder of a checkout: it keeps the one it has, else its own.
        val dir = if (s.role == "device" && !s.dataFixed) File(place.home, "data").path else s.dataDir?.trim()
        val keepDir = { if (install.installed && dir != null) writeDataDir(dir, place, s.checkout) }
        if (s.role == "device")
            steps(
                Triple(
                    "Python environment",
                    listOf(install.uv, "sync", "--frozen", "--no-dev", "--package", "clark-windows"),
                    null,
                ),
                Triple("Voice activity model", python("-m", "clark.device", "models"), null),
                before = keepDir,
                then = done,
            )
        else
            steps(
                Triple("Python environment", listOf(install.uv, "sync", "--frozen", "--no-dev"), null),
                Triple(null, python("-m", "clark.setup", "install"), installAnswers(s)),
                before = keepDir,
                then = done,
            )
    }

    /** This Main PC's address, then Clark starts with it. [move]: taken from the Main PC that has it. */
    private fun address(move: Boolean) =
        steps(addressStep(install.python.path, move)) {
            s.host = jsonObject(s.last)?.str("host")
            start(reached = true)
        }

    /** The scheduled task, registered and started; one that runs starts again. [reached]: with this PC's address. */
    private fun start(reached: Boolean = false) =
        steps(taskStep(install.python.path, s)) {
            if (reached) addressPending(place).delete()
            s.step = Step.Done
        }

    /** Clark works on this computer alone until the address is there. */
    private fun later() {
        if (!resumed) return start()
        s.failed = false
        s.step = Step.Done
    }

    /** The app started with [addressPending] there: it asks again, without the sign-in. */
    fun resume() {
        resumed = true
        s.step = Step.Address
        s.checked = true
        address(move = false)
    }

    private fun next() {
        if (s.part == Part.Installer && s.step == s.steps().last()) {
            runCatching { roleFile(place).apply { parentFile.mkdirs() }.writeText(s.role) }
            finished()
            return
        }
        when (s.step) {
            Step.Role -> {
                roleFile(place).delete() // finished only when the last step writes it again
                s.next()
                if (s.role == "device") install()
            }
            Step.Secrets -> {
                s.next()
                install()
            }
            Step.SignIn ->
                steps(signInStep(install.python.path, s)) {
                    if (s.role == "device") return@steps start()
                    addressPending(place).apply { parentFile.mkdirs() }.writeText("")
                    s.step = Step.Address
                    address(move = false)
                }
            else -> s.next()
        }
    }

    val actions =
        SetupActions(
            next = ::next,
            // Back from a failed install: to the answers it ran with (the device's has none: the role).
            back = {
                if (s.step == Step.Install) {
                    s.failed = false
                    s.step = if (s.role == "device") Step.Role else Step.Secrets
                } else s.back()
            },
            runAgain = {
                s.works.clear()
                s.stepOf = null
                s.last = ""
                again?.invoke()
            },
            copy = ::copyText,
            move = {
                triesLeft.clear() // the window is open now: a failure shows at once
                address(move = true)
            },
            later = ::later,
        )
}

/** Puts [text] on the clipboard (Copy log, Copy). */
fun copyText(text: String) = Toolkit.getDefaultToolkit().systemClipboard.setContents(StringSelection(text), null)

private fun installAnswers(s: SetupState) =
    JsonObject(
        mapOf(
            "mode" to JsonPrimitive(if (s.hosted) "hosted" else "local"),
            "auth_url" to JsonPrimitive(s.authUrl.trim()),
            "hosted" to
                if (!s.hosted) JsonNull
                else
                    JsonObject(
                        mapOf(
                            "api_url" to text(s.apiUrl),
                            "access_token" to text(s.accessToken),
                            "db_password" to text(s.dbPassword),
                            "service_key" to text(s.serviceKey),
                        )
                    ),
            "google_client" to
                if (s.clientId.isBlank()) JsonNull
                else JsonObject(mapOf("client_id" to text(s.clientId), "client_secret" to text(s.clientSecret))),
        )
    )

/** The app's own steps, in order; a device-only computer has `clark.device`, no `clark.setup` and no address. */
internal fun signInStep(python: String, s: SetupState): Triple<String?, List<String>, JsonElement?> =
    Triple(
        null,
        listOf(python, "-m", if (s.role == "device") "clark.device.setup" else "clark.setup", "signin"),
        signInAnswers(s),
    )

internal fun addressStep(python: String, move: Boolean): Triple<String?, List<String>, JsonElement?> =
    Triple(null, listOf(python, "-m", "clark.setup", "address"), JsonObject(mapOf("move" to JsonPrimitive(move))))

internal fun taskStep(python: String, s: SetupState): Triple<String?, List<String>, JsonElement?> =
    Triple(
        null,
        listOf(python, "-m", "clark.device.setup", "task"),
        JsonObject(mapOf("role" to JsonPrimitive(s.role))),
    )

/** The `SignIn` answers (clark.device.setup): this computer's one sign-in, which the app shares. */
private fun signInAnswers(s: SetupState) =
    JsonObject(
        buildMap {
            if (s.role == "device") put("url", JsonPrimitive(s.url.trim()))
            put("publishable_key", text(s.key))
            put("totp", JsonPrimitive(s.totp.trim()))
            put("email", JsonPrimitive(s.email.trim()))
            put("password", JsonPrimitive(s.password))
        }
    )
