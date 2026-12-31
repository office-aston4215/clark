package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import com.aston4215.clark.ui.EMPTY
import com.aston4215.clark.ui.compareVersions
import com.aston4215.clark.ui.str
import com.sun.jna.platform.win32.Advapi32Util
import com.sun.jna.platform.win32.WinReg
import java.io.File
import java.net.URI
import java.nio.channels.FileChannel
import java.nio.channels.FileLock
import java.nio.file.Files
import java.nio.file.StandardOpenOption
import java.time.LocalDate
import java.time.format.DateTimeFormatter
import java.util.Base64
import kotlin.system.exitProcess
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

/**
 * Clark's own Windows install, update and uninstall (boards ReinstallWin and UninstallWin). `Clark-Setup-<version>.exe`
 * (IExpress, `build.gradle.kts` `packageSetup`) unpacks the app image to a temporary folder and runs its `Clark.exe
 * --install`; the Installed apps entry runs the installed `Clark.exe --uninstall`. This file holds the plain functions;
 * [installerWindow] runs them and [InstallerView] draws the boards.
 *
 * `--root <dir>` (as the Prototype's): a test install under that folder, with its own Installed apps entry
 * (`Clark.Test`), that never touches the scheduled tasks, Clark's processes, keys, the WSL distro or the database.
 */
class Place(val root: File? = null) {
    val test
        get() = root != null

    private val local = root ?: File(System.getenv("LOCALAPPDATA"))
    val programs = File(local, "Programs\\Clark")
    val exe = File(programs, "Clark.exe")
    /** What an update keeps to undo itself ([Previous]); there only while one runs, or after one that was cut short. */
    val previous = File(local, "Programs\\Clark.previous")
    /** `%LOCALAPPDATA%\Clark`: config.json, setup.log and (by default) the data folder. */
    val home = File(local, "Clark")
    val resources = File(programs, "app\\resources")
    val tree = File(resources, "clark")
    val install
        get() = Installation(tree, File(resources, "uv.exe").path, installed = true)

    val key = "HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\" + if (test) "Clark.Test" else "Clark"
    val shortcut =
        File(
            if (test) local else File(System.getenv("APPDATA"), "Microsoft\\Windows\\Start Menu\\Programs"),
            "Clark.lnk",
        )
    /** Every line setup and the installer wrote (boards SetupFailWin, ReinstallWin), kept after they close. */
    val log = File(home, "setup.log")

    /** config.json, empty when there is none; throws when it cannot be read as JSON. */
    fun config(): JsonObject =
        File(home, "config.json").let {
            if (it.isFile) Json.parseToJsonElement(it.readText()).jsonObject else EMPTY
        }

    /** The data folder: config.json's `data_dir` (setup writes it), else `<home>\data`. */
    fun dataDir(): File = runCatching { config() }.getOrNull()?.str("data_dir")?.let { File(it) } ?: File(home, "data")

    /** The data folder is Clark's to delete: under its home, or marked when setup took it. */
    fun ownsData(): Boolean =
        dataDir().let { it.normalize().startsWith(home.normalize()) || File(it, DATA_MARK).isFile }
}

/** The empty file that marks a data folder outside [Place.home] as Clark's ([writeDataDir]). */
const val DATA_MARK = ".clark-data"

/** A path as the boards write it: one under `%LOCALAPPDATA%` from there, any other in full. */
fun short(file: File): String {
    val base = System.getenv("LOCALAPPDATA") ?: return file.path
    return if (file.path.startsWith(base, ignoreCase = true)) "%LOCALAPPDATA%" + file.path.substring(base.length)
    else file.path
}

const val PUBLISHER = "Aston4215"
const val DISTRO = "clark-db"
/** The scheduled tasks `clark.device.setup task` registers (clients/windows/src/clark/device/tasks.py). */
val TASKS = listOf("Clark Supervisor", "Clark Device")

/** What this computer is: from its scheduled task, else what setup wrote; null: setup never finished here. */
fun roleOf(tasks: List<String>, stored: String?): String? =
    when {
        "Clark Supervisor" in tasks -> "main"
        "Clark Device" in tasks -> "device"
        else -> stored?.trim()?.takeIf { it == "main" || it == "device" }
    }

/** The keyring service of Clark's entries (shared/src/clark/common/config.py KEYRING_SERVICE). */
const val KEYRING = "clark.core"
/** Kept by "Remove everything": the backups it leaves would be unreadable without it (config.py BACKUP_KEY). */
const val BACKUP_KEY = "backup.key"

class StepFailed(message: String) : Exception(message)

fun quoted(text: String) = "'" + text.replace("'", "''") + "'"

/** A script as `-EncodedCommand` takes it. */
private fun encoded(script: String) = Base64.getEncoder().encodeToString(script.toByteArray(Charsets.UTF_16LE))

/** Runs a PowerShell script (passed encoded, so no quoting reaches the command line); its exit code and output. */
fun powershell(script: String): Pair<Int, String> {
    val full =
        "\$ErrorActionPreference = 'Stop'; \$ProgressPreference = 'SilentlyContinue'; " +
            "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $script"
    val (code, out) =
        run(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-EncodedCommand",
            encoded(full),
        )
    return code to out.trim()
}

private fun ps(script: String, what: String): String {
    val (code, out) = powershell(script)
    if (code != 0) throw StepFailed("$what failed: ${out.lines().firstOrNull { it.isNotBlank() } ?: "exit code $code"}")
    return out
}

// ---------- the Installed apps entry and the shortcut ----------

/** Settings › Apps › Installed apps: name, version, publisher, icon, size and how to uninstall (as the Prototype's). */
fun uninstallValues(
    place: Place,
    version: String,
    sizeKb: Long,
    today: LocalDate = LocalDate.now(),
): List<Pair<String, Any>> {
    val root = place.root?.let { " --root \"${it.path}\"" } ?: ""
    return listOf(
        "DisplayName" to if (place.test) "Clark (test)" else "Clark",
        "DisplayVersion" to version,
        "Publisher" to PUBLISHER,
        "DisplayIcon" to "${place.exe.path},0",
        "InstallLocation" to place.programs.path,
        "UninstallString" to "\"${place.exe.path}\" --uninstall$root",
        "QuietUninstallString" to "\"${place.exe.path}\" --uninstall --quiet$root",
        "InstallDate" to today.format(DateTimeFormatter.BASIC_ISO_DATE),
        "EstimatedSize" to sizeKb.toInt(),
        "NoModify" to 1,
        "NoRepair" to 1,
    )
}

fun registerScript(place: Place, values: List<Pair<String, Any>>): String = buildString {
    append("\$k = ${quoted(place.key)}; New-Item -Path \$k -Force | Out-Null; ")
    for ((name, value) in values) {
        val type = if (value is Int) "DWord" else "String"
        val v = if (value is Int) value.toString() else quoted(value.toString())
        append("New-ItemProperty -Path \$k -Name ${quoted(name)} -Value $v -PropertyType $type -Force | Out-Null; ")
    }
    append("\$l = (New-Object -ComObject WScript.Shell).CreateShortcut(${quoted(place.shortcut.path)}); ")
    append("\$l.TargetPath = ${quoted(place.exe.path)}; \$l.WorkingDirectory = ${quoted(place.programs.path)}; ")
    append("\$l.IconLocation = ${quoted(place.exe.path + ",0")}; \$l.Description = 'Clark'; \$l.Save()")
    // Start at sign-in without a window (Shell.kt); a test install never starts by itself.
    if (!place.test)
        append(
            "; New-ItemProperty -Path $RUN -Name 'Clark' -Value ${quoted("\"${place.exe.path}\" --background")} -PropertyType String -Force | Out-Null"
        )
}

private const val RUN = "'HKCU:\\Software\\Microsoft\\Windows\\CurrentVersion\\Run'"

/** The entry, the Start-menu shortcut and the start-at-sign-in value `Run\Clark`. */
fun unregisterScript(place: Place): String =
    "Remove-Item -Path ${quoted(place.key)} -Recurse -Force -ErrorAction SilentlyContinue; " +
        "Remove-Item -LiteralPath ${quoted(place.shortcut.path)} -Force -ErrorAction SilentlyContinue; " +
        (if (place.test) "" else "Remove-ItemProperty -Path $RUN -Name 'Clark' -ErrorAction SilentlyContinue; ") +
        "exit 0" // a missing value fails $? and the exit code, not the step

/** The installed version, from the Installed apps entry; null when Clark is not installed this way. */
fun installedVersion(place: Place): String? =
    runCatching { // read in place: a PowerShell start would hold the window back
        Advapi32Util.registryGetStringValue(
            WinReg.HKEY_CURRENT_USER,
            place.key.removePrefix("HKCU:\\"),
            "DisplayVersion",
        )
    }
    .getOrNull()
    ?.trim()
    ?.takeIf { it.isNotEmpty() }

fun register(place: Place, version: String) {
    val kb = place.programs.walk().filter { it.isFile }.sumOf { it.length() } / 1024
    ps(registerScript(place, uninstallValues(place, version, kb)), "Adding Clark to Installed apps")
}

// ---------- the scheduled tasks and Clark's processes ----------

private val taskNames = TASKS.joinToString(",") { quoted(it) }

/** Clark's Python processes, as `backup/pause.py` finds them (`-m clark.<module>`). */
private const val CLARK_PROCESSES =
    "@(Get-CimInstance Win32_Process | Where-Object { \$_.Name -like 'python*' -and \$_.CommandLine -match '-m clark\\.' })"

/**
 * Pausing as `backup/pause.py` does, for each Clark task there is: disabled (not only stopped: it starts again every
 * minute), then every Clark process stopped until none is left. Prints `<stopped>|<task,task>`. [remove] unregisters
 * the tasks instead (uninstall). Run here, not in Python: a repair must work when the environment is broken.
 */
fun stopScript(remove: Boolean): String =
    "\$t = @(Get-ScheduledTask -TaskName $taskNames -ErrorAction SilentlyContinue); " +
        "\$t | Stop-ScheduledTask -ErrorAction SilentlyContinue; " +
        (if (remove) "\$t | Unregister-ScheduledTask -Confirm:\$false; "
        else "\$t | Disable-ScheduledTask | Out-Null; ") +
        "\$ids = @{}; for (\$i = 0; \$i -lt 30; \$i++) { \$p = $CLARK_PROCESSES; if (\$p.Count -eq 0) { break }; " +
        "\$p | ForEach-Object { \$ids[\$_.ProcessId] = 1; Stop-Process -Id \$_.ProcessId -Force -ErrorAction SilentlyContinue }; " +
        "Start-Sleep -Seconds 1 }; " +
        "if ($CLARK_PROCESSES.Count) { throw 'Clark processes are still running after 30 s' }; " +
        "'' + \$ids.Count + '|' + ((\$t | ForEach-Object { \$_.TaskName }) -join ',')"

/** Enables and starts [tasks] again, then waits up to a minute for [expect] Clark processes; prints how many run. */
fun resumeScript(tasks: List<String>, expect: Int): String {
    if (tasks.isEmpty()) return "0"
    return "\$t = @(Get-ScheduledTask -TaskName ${tasks.joinToString(",") { quoted(it) }} -ErrorAction SilentlyContinue); " +
        "\$t | Enable-ScheduledTask | Out-Null; \$t | Start-ScheduledTask; " +
        "\$n = 0; for (\$i = 0; \$i -lt 60; \$i++) { \$n = $CLARK_PROCESSES.Count; if (\$n -ge $expect) { break }; Start-Sleep -Seconds 1 }; \$n"
}

class Stopped(val processes: Int, val tasks: List<String>)

fun parseStopped(out: String): Stopped {
    val (n, tasks) = out.lines().last().split("|", limit = 2).let { it[0] to it.getOrElse(1) { "" } }
    return Stopped(n.trim().toIntOrNull() ?: 0, tasks.split(",").map { it.trim() }.filter { it.isNotEmpty() })
}

fun stopClark(remove: Boolean): Stopped =
    parseStopped(ps(stopScript(remove), if (remove) "Removing the scheduled tasks" else "Pausing Clark"))

fun resumeClark(tasks: List<String>, expect: Int): Int =
    ps(resumeScript(tasks, expect), "Resuming Clark").lines().last().trim().toIntOrNull() ?: 0

/** This process and the ones that started it: the jpackage launcher Clark.exe may hold the JVM in a job of its own. */
fun selfAndParents(): List<Long> =
    generateSequence(ProcessHandle.current()) { it.parent().orElse(null) }
        .takeWhile {
            it == ProcessHandle.current() ||
                it.info().command().map { c -> c.endsWith("Clark.exe", ignoreCase = true) }.orElse(false)
        }
        .map { it.pid() }
        .toList()

/**
 * A checkout's build of the app (`Clark-0.1.0.exe`), or the installed `Clark.exe`; never `Clark-Setup-<version>.exe`.
 */
private val clarkApp = Regex("""Clark(-\d[\d.]*)?\.exe""", RegexOption.IGNORE_CASE)

/**
 * A Clark window to end: one running from [dir], or with [anyClark] any build of the app. A window left from another
 * build holds `ui.lock`, and the new Clark then hands off to it and shows nothing (Overlay.kt `handOff`).
 */
fun clarkWindow(command: String, dir: File, anyClark: Boolean): Boolean =
    command.startsWith(dir.path + File.separator, ignoreCase = true) ||
        (anyClark && clarkApp.matches(File(command).name))

/** Ends the Clark windows of [clarkWindow]; never this process or its launcher. */
fun stopWindows(dir: File, anyClark: Boolean) {
    val self = selfAndParents()
    ProcessHandle.allProcesses()
        .filter { p ->
            p.pid() !in self && p.info().command().map { clarkWindow(it, dir, anyClark) }.orElse(false)
        }
        .forEach { p ->
            p.destroyForcibly()
            runCatching { p.onExit().get(5, java.util.concurrent.TimeUnit.SECONDS) }
        }
}

// ---------- files ----------

/**
 * Mirrors the app image [from] into [to] (robocopy /MIR, every file copied again so a repair puts back each one),
 * leaving what lives in the installed tree only: the environment (`.venv`), a data folder of a tree without
 * config.json, and the Hosted link (`supabase\.temp`, `.branches`). Excluded folders are never purged, nor copied out
 * of an installed tree ([Previous]). Not [all]: a file of the same size and time is left alone, in use or not.
 */
fun robocopyArgs(from: File, to: File, all: Boolean = true): List<String> {
    val stays =
        listOf(from, to).flatMap { image ->
            listOf(".venv", "data", "supabase\\.temp", "supabase\\.branches").map {
                File(image, "app\\resources\\clark\\$it").path
            }
        }
    return listOf(
        "robocopy",
        from.path,
        to.path,
        "/MIR",
        "/R:2",
        "/W:1",
        "/NDL",
        "/NJH",
        "/NJS",
        "/NP",
        "/NC",
        "/NS",
        "/XD",
    ) + stays + if (all) listOf("/IS", "/IT", "/IM") else emptyList()
}

suspend fun copyProgram(from: File, to: File, progress: (String) -> Unit, say: (String) -> Unit, all: Boolean = true) =
    withContext(Dispatchers.IO) {
        val total = from.walk().count { it.isFile }.coerceAtLeast(1)
        var done = 0
        val p = ProcessBuilder(robocopyArgs(from, to, all)).redirectErrorStream(true).start()
        p.inputStream.bufferedReader().forEachLine { line ->
            if (line.isBlank()) return@forEachLine
            done++
            progress("${(done * 100 / total).coerceAtMost(100)}%")
            if (done % 200 == 0) say(line.trim())
        }
        val code = p.waitFor()
        if (code >= 8)
            throw StepFailed(
                "Copying the program files failed (robocopy exit code $code). A file may be in use: close Clark and run again."
            )
    }

/**
 * The program files an update replaces, kept beside them until the new ones are in use. An update that stops before
 * then puts them back; one that has reached the database never does, as an older Clark cannot work on a newer database.
 */
class Previous(private val place: Place) {
    private val files = File(place.previous, "files")
    /**
     * [files] is a whole copy; holds its version. Written last and deleted first: a copy that was cut short is never
     * put back.
     */
    private val whole = File(place.previous, "whole")
    /** The database step began and did not end: the installed files may be newer than the database. */
    private val between = File(place.previous, "between")

    /** The installed files and the database belong together, or [putBack] can make it so. */
    val usable
        get() = !between.exists()

    /** Keeps the installed files. After an update that was cut short they are a mix: what it kept stays then. */
    suspend fun keep(version: String) {
        if (!usable || whole.exists()) return
        files.mkdirs()
        copyProgram(place.programs, files, {}, {})
        val part = File(place.previous, "whole.part").apply { writeText(version) }
        if (!part.renameTo(whole)) throw StepFailed("Could not write ${whole.path}.")
    }

    /** The version of the whole copy; null when there is none. */
    fun kept(): String? = if (whole.exists()) whole.readText() else null

    /**
     * An installed file that is still the old one is not written, so a program that holds it does not matter. The bytes
     * decide: the setup gives every file one time, so a new file can have the size and the time of the old one.
     */
    suspend fun putBack() {
        if (!whole.exists()) return
        for (old in files.walk().filter { it.isFile }) {
            val now = File(place.programs, old.relativeTo(files).path)
            if (now.isFile && Files.mismatch(old.toPath(), now.toPath()) != -1L) deleteAll(now)
        }
        copyProgram(files, place.programs, {}, {}, all = false)
    }

    /** Nothing is put back from here on: before the first migration, and once the new files are the installed ones. */
    fun drop() {
        if (!whole.delete() && whole.exists()) throw StepFailed("Could not delete ${whole.path}: it is in use.")
    }

    fun databaseBegins() {
        place.previous.mkdirs()
        between.createNewFile()
        try {
            drop()
        } catch (e: StepFailed) {
            between.delete() // no migration ran
            throw e
        }
    }

    fun databaseEnded() {
        between.delete()
    }

    /** Takes the space back; what is in use waits for the next update. */
    fun clear() {
        runCatching {
            drop()
            deleteAll(place.previous)
        }
    }
}

/**
 * The migration files this version brings that the installed tree does not have (board: "applies 3 new migrations").
 */
fun newMigrations(newTree: File, oldTree: File): Int {
    fun names(tree: File) =
        File(tree, "supabase\\migrations").list { _, n -> n.endsWith(".sql") }?.toSet() ?: emptySet()
    return (names(newTree) - names(oldTree)).size
}

/** Deletes [dir] but [keep] (and the folders holding it); [dir] itself goes when nothing is kept in it. */
fun removeKeeping(dir: File, keep: File) {
    if (!dir.exists()) return
    val k = keep.absoluteFile.normalize()
    for (child in dir.listFiles().orEmpty()) {
        val c = child.absoluteFile.normalize()
        when {
            c == k -> {}
            k.startsWith(c) && child.isDirectory -> removeKeeping(child, keep)
            else -> deleteAll(child)
        }
    }
    if (dir.listFiles().isNullOrEmpty()) dir.delete()
}

/**
 * Deletes [root] and all under it, read-only files too (OpenVINO writes its compile-cache blobs read-only, and
 * `deleteRecursively` stops at them). The failure names the first file that stayed: one that is in use.
 */
fun deleteAll(root: File) {
    val stayed =
        root
            .walkBottomUp()
            .filterNot {
                it.setWritable(true)
                it.delete() || !it.exists()
            }
            .firstOrNull()
    if (stayed != null) throw StepFailed("Could not delete ${stayed.path}: it is in use.")
}

/** Removes Clark's data and its home but the backups; a data folder Clark did not make stays whole. */
fun removeData(place: Place) {
    val data = place.dataDir()
    val backups = File(data, "backups")
    if (place.ownsData())
        try {
            removeKeeping(data, backups)
        } catch (e: StepFailed) {
            File(data, DATA_MARK).createNewFile() // it may have gone first: the next try must still know the folder
            throw e
        }
    removeKeeping(place.home, backups)
}

/** Bytes under [dir] but [keep]. */
fun sizeKeeping(dir: File, keep: File): Long {
    val k = keep.absoluteFile.normalize()
    return dir.walk().onEnter { it.absoluteFile.normalize() != k }.filter { it.isFile }.sumOf { it.length() }
}

fun bytes(n: Long): String =
    when {
        n >= 1L shl 30 -> "%.1f GB".format(n / (1L shl 30).toDouble())
        n >= 1L shl 20 -> "${n shr 20} MB"
        n >= 1L shl 10 -> "${n shr 10} KB"
        else -> "$n bytes"
    }

/** Waits for [pids], then removes [dir] by way of [gone]; [tell]: says so when a program still holds a file in it. */
fun removalScript(dir: File, gone: File, pids: List<Long>, tell: Boolean): String =
    "Wait-Process -Id ${pids.joinToString(",")} -ErrorAction SilentlyContinue; " +
        "Rename-Item -LiteralPath ${quoted(dir.path)} -NewName ${quoted(gone.name)} -ErrorAction SilentlyContinue; " +
        "Remove-Item -LiteralPath ${quoted(gone.path)} -Recurse -Force -ErrorAction SilentlyContinue" +
        if (!tell) ""
        else
            "; \$left = @(${quoted(dir.path)}, ${quoted(gone.path)}) | Where-Object { Test-Path -LiteralPath \$_ }; " +
                "if (\$left) { (New-Object -ComObject WScript.Shell).Popup(\"A program still uses files of Clark. Delete this folder by hand: \$left\", 0, 'Clark', 48) | Out-Null }"

/**
 * Removes [dir] once this process has exited: it runs from there (the Prototype's FolderRemoval). The folder is renamed
 * the moment the process is gone and the renamed one deleted, so a slow delete never reaches files installed after it.
 */
fun removeAfterExit(dir: File, tell: Boolean) {
    val gone = File(dir.parentFile, dir.name + ".removing-" + System.currentTimeMillis())
    ProcessBuilder(
            "powershell.exe",
            "-NoProfile",
            "-NonInteractive",
            "-WindowStyle",
            "Hidden",
            "-EncodedCommand",
            encoded(removalScript(dir, gone, selfAndParents(), tell)),
        )
        .directory(dir.parentFile)
        .start()
}

// ---------- keys and the WSL distro ----------

/** `cmdkey /list` as (target, its other lines). */
private fun keyBlocks(list: String): List<Pair<String, List<String>>> {
    val blocks = mutableListOf<Pair<String, MutableList<String>>>()
    for (line in list.lines()) {
        if ("target=" in line) blocks += line.substringAfter("target=").trim() to mutableListOf()
        else blocks.lastOrNull()?.second?.add(line.trim())
    }
    return blocks
}

/** Clark's Credential Manager targets in `cmdkey /list`: `clark.core` and `<name>@clark.core`, but the backup key's. */
fun clarkKeys(cmdkeyList: String): List<String> =
    keyBlocks(cmdkeyList)
        .filter { (target, rest) ->
            when {
                target == "$BACKUP_KEY@$KEYRING" -> false
                target == KEYRING -> rest.none { it.endsWith(" $BACKUP_KEY") } // keyring's newest entry; User: its name
                else -> target.endsWith("@$KEYRING")
            }
        }
        .map { it.first }
        .distinct()

/**
 * The names of Clark's stored keys. keyring keeps the newest under the bare service, named only by its User line; that
 * line's label is in Windows' language, so the last word of each line counts (the others match no key's name).
 */
fun keyNames(cmdkeyList: String): Set<String> =
    keyBlocks(cmdkeyList)
        .flatMap { (target, rest) ->
            if (target == KEYRING) rest.map { it.substringAfterLast(' ') }
            else listOf(target).filter { it.endsWith("@$KEYRING") }.map { it.removeSuffix("@$KEYRING") }
        }
        .toSet()

fun storedKeys(): Set<String> = keyNames(run("cmdkey", "/list").second)

private fun run(vararg command: String): Pair<Int, String> {
    val p = ProcessBuilder(*command).redirectErrorStream(true).start()
    p.outputStream.close()
    val out = p.inputStream.readBytes()
    return p.waitFor() to String(out, Charsets.UTF_8).replace("\u0000", "") // wsl.exe writes UTF-16LE
}

/** Clark's scheduled tasks on this computer, paused ones too (read only). A query that cannot run proves no absence. */
fun registeredTasks(): List<String> = TASKS.filter { name ->
    runCatching { run("schtasks.exe", "/Query", "/TN", name).first == 0 }.getOrDefault(true)
}

fun keyTargets(): List<String> = clarkKeys(run("cmdkey", "/list").second)

fun deleteKeys(targets: List<String>) {
    for (t in targets) run("cmdkey", "/delete:$t").let { (code, out) ->
        if (code != 0) throw StepFailed("Deleting key $t failed: ${out.trim()}")
    }
}

/** Whether Clark's distro is registered for this user: from the registry, so WSL need not start or answer. */
fun distroExists(): Boolean =
    run("reg.exe", "query", "HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Lxss", "/s", "/v", "DistributionName")
        .second
        .lines()
        .any { it.trim().split(Regex("\\s+")).lastOrNull() == DISTRO }

fun unregisterDistro() {
    val (code, out) = run("wsl.exe", "--unregister", DISTRO)
    if (code != 0) throw StepFailed("wsl --unregister $DISTRO failed: ${out.trim()}")
}

// ---------- what the window shows, and the steps ----------

enum class Flow {
    Install,
    Update,
    Uninstall,
}

enum class Screen {
    Choose,
    Confirm,
    Working,
    Setup,
    Done,
    Failed,
}

/**
 * The uninstaller's real figures (board UninstallWin). [hosted]: the host of the data project; [backupKey]: it is
 * stored; [foreign]: Clark did not make the data folder, so it is never deleted.
 */
class Facts(
    val data: String,
    val bytes: Long,
    val keys: Int,
    val distro: Boolean,
    val backups: Boolean,
    val hosted: String? = null,
    val backupKey: Boolean = false,
    val foreign: Boolean = false,
)

/** What "Remove everything" leaves, and where it is. */
fun stays(f: Facts?): String {
    val parts = buildList {
        if (f?.foreign == true) add("the folder ${f.data}, which Clark did not make")
        else if (f?.backups == true) add("the backups in ${f.data}\\backups")
        if (f?.backupKey == true) add("backup.key in Credential Manager" + if (f.backups) ", which opens them" else "")
        f?.hosted?.let { add("your Hosted project $it with all its data") }
    }
    return if (parts.isEmpty()) "" else "Not deleted: ${parts.joinToString("; ")}."
}

class InstallerState(flow: Flow, val version: String, val installed: String? = null) {
    var flow by mutableStateOf(flow)
    var screen by mutableStateOf(if (flow == Flow.Install) Screen.Working else Screen.Choose)
    /**
     * The same version is installed: its files are put back. Another version is an update, or an older one that asks
     * first.
     */
    val repair = installed == version
    /** This installer is older than what is installed. */
    val older
        get() = installed != null && compareVersions(version, installed) < 0

    var everything by mutableStateOf(false)
    var migrations by mutableStateOf(0)
    /** main, device, or null: an update has only the steps this computer needs. */
    var role by mutableStateOf<String?>(null)
    var facts by mutableStateOf<Facts?>(null)
    /** Why [facts] could not be read: nothing is removed then. */
    var unread by mutableStateOf<String?>(null)
    val works = mutableStateListOf<Work>()
    var busy by mutableStateOf(false)
    var last by mutableStateOf("")
    val log = mutableStateListOf<String>()
    var elapsed by mutableStateOf(0L)
    /** Clark processes running again after an update; null when Clark had no task to resume. */
    var back by mutableStateOf<Int?>(null)
    /** Clark answered after the update: ui-api on the Main Computer, a running process on a device. */
    var answers by mutableStateOf(false)
    /** The update stopped and the version before it is back in place. */
    var restored by mutableStateOf(false)
    /** The pause failed over files that an update before this one left mixed: they must not be started. */
    var mixed by mutableStateOf(false)
    /** The program folder is really gone (an uninstall from Installed apps runs from it: only after it closes). */
    var gone by mutableStateOf(false)
    var quiet = false
    /** A fresh install's setup (every step but the sign-in), run in this window once the files are in. */
    var setup by mutableStateOf<SetupState?>(null)
    var logFile: File? = null
    /** A step of the installer or of its setup runs: the window does not close. */
    val working: Boolean
        get() = busy || setup?.busy == true

    fun say(line: String) {
        log += line
        last = line
        logFile?.let { f ->
            runCatching {
                f.parentFile.mkdirs()
                f.appendText(line + "\n")
            }
        }
    }
}

/** The step after the choice is a question: everything is deleted, or an older version goes over a newer one. */
fun asksFirst(s: InstallerState): Boolean =
    s.screen == Screen.Choose && if (s.flow == Flow.Uninstall) s.everything else s.older

class Job(val label: String, val run: suspend (Work) -> Unit)

/** The done screen's title and line; "running" only with proof. */
fun doneWords(s: InstallerState): Pair<String, String> {
    val what =
        (if (s.flow == Flow.Install) "Installed" else if (s.repair) "Repaired" else "Updated") +
            " in ${duration(s.elapsed)}."
    val installed = "Clark ${s.version} is installed"
    val n = s.back
    return when {
        s.flow == Flow.Install -> installed to "$what Open Clark to sign in."
        n == null -> installed to what
        n == 0 -> installed to "$what No Clark process has started yet. Windows tries again every minute."
        s.answers -> "Clark ${s.version} is running" to "$what ${plural(n, "process is", "processes are")} back."
        else -> installed to "$what ${plural(n, "process is", "processes are")} back, but Clark does not answer yet."
    }
}

fun goneWords(s: InstallerState): Pair<String, String> {
    val data =
        if (!s.everything) "Your data folder and keys were kept. Run the installer again to pick up where you left off."
        else "Clark's data and keys on this computer were deleted. ${stays(s.facts)}".trim()
    return if (s.gone) "Clark is uninstalled" to data
    else "Close to finish" to "The program files are deleted when you close this window. $data"
}

fun plural(n: Int, one: String, many: String = one + "s") = "$n ${if (n == 1) one else many}"

/** What an update does to this computer outside the program folder; a test install does none of it but [register]. */
open class Machine(private val place: Place) {
    open fun role(): String? =
        if (place.test) null else roleOf(registeredTasks(), roleFile(place).takeIf { it.isFile }?.readText())

    /** Null: skipped. */
    open fun pause(): Stopped? = if (place.test) null else stopClark(remove = false)

    open fun resume(tasks: List<String>, expect: Int): Int = if (place.test) 0 else resumeClark(tasks, expect)

    open fun register(version: String) = register(place, version)

    /** [runSetup]: null when it is done, else why not. */
    open suspend fun run(root: File, command: List<String>, input: JsonElement?, say: (String) -> Unit): String? =
        runSetup(root, command, input, say)
}

/**
 * Runs the flow's steps on [s]; [source] is the app image this installer runs from (null when it is the installed one).
 */
class Installer(
    val place: Place,
    val s: InstallerState,
    private val source: File?,
    private val machine: Machine = Machine(place),
) {
    private val previous = Previous(place)
    private var stopped = Stopped(0, emptyList())
    /** The steps so far can be undone: the database is as it was, and the files before them were whole. */
    private var undoable = false
    /** The environment may be the new version's. */
    private var synced = false
    /** The Installed apps entry may say the new version. */
    private var entered = false
    private var jobs: List<Job> = emptyList()
    private var at = 0

    /** The figures the first screen shows: the new migrations (update), the data, keys and distro (uninstall). */
    fun prepare() {
        if (s.flow == Flow.Update) s.role = machine.role()
        if (s.flow == Flow.Update && source != null)
            s.migrations = newMigrations(File(source, "app\\resources\\clark"), place.tree)
        if (s.flow == Flow.Uninstall) {
            val data = place.dataDir()
            val backups = File(data, "backups")
            s.facts =
                Facts(
                    short(data),
                    sizeKeeping(data, backups),
                    if (place.test) 0 else keyTargets().size,
                    !place.test && distroExists(),
                    !backups.list().isNullOrEmpty(),
                    hosted =
                        runCatching { place.config() }
                            .getOrNull()
                            ?.takeIf { it.str("mode") == "hosted" }
                            ?.let {
                                runCatching { URI(it.str("api_url").orEmpty()).host }.getOrNull() ?: "your own project"
                            },
                    backupKey = !place.test && BACKUP_KEY in storedKeys(),
                    foreign = !place.ownsData(),
                )
        }
    }

    fun plan(): List<Job> =
        when (s.flow) {
            Flow.Install ->
                listOf(
                    Job("Copy program files") { w -> copy(w) },
                    Job("Add Clark to Start and Installed apps") { register(place, s.version) },
                )
            Flow.Update ->
                buildList {
                    val role = s.role
                    add(Job("Pause Clark") { w -> pause(w) })
                    add(
                        Job("Replace program files") { w ->
                            previous.keep(s.installed.orEmpty())
                            copy(w)
                        }
                    )
                    if (role != null)
                        add(
                            Job("Sync the environment") {
                                synced = true
                                sync(role)
                            }
                        )
                    if (role == "main")
                        add(
                            Job(
                                if (s.migrations > 0) "Apply ${plural(s.migrations, "migration")}"
                                else "Check the migrations"
                            ) {
                                previous.databaseBegins()
                                undoable = false
                                python("-m", "clark.setup", "migrate")
                                previous.databaseEnded()
                            }
                        )
                    if (s.repair && role != null)
                        add(
                            Job("Register the scheduled task again") {
                                python("-m", "clark.device.setup", "task", input = """{"role": "$role"}""")
                            }
                        )
                    add(
                        Job("Update the Installed apps entry") {
                            entered = true
                            machine.register(s.version) // after the sync: its size holds the environment
                            previous.drop()
                            undoable = false
                        }
                    )
                    if (role != null)
                        add(
                            Job("Resume Clark") {
                                // Repair registered a task that was gone: it is there to start now.
                                val tasks = stopped.tasks.ifEmpty { if (s.repair) registeredTasks() else emptyList() }
                                if (tasks.isEmpty()) return@Job
                                val n = machine.resume(tasks, stopped.processes.coerceAtLeast(1))
                                s.back = n
                                s.answers =
                                    n > 0 &&
                                        (role == "device" ||
                                            (1..60).any {
                                                answersHere() ||
                                                    kotlin.run {
                                                        Thread.sleep(1000)
                                                        false
                                                    }
                                            })
                            }
                        )
                }
            Flow.Uninstall ->
                buildList {
                    val f = s.facts
                    add(
                        Job("Stop Clark and remove the scheduled tasks") { w ->
                            if (!place.test) {
                                stopped = stopClark(remove = true)
                                w.label =
                                    "Stop Clark: ${plural(stopped.tasks.size, "task")} removed, ${plural(stopped.processes, "process", "processes")} stopped"
                            }
                            stopWindows(place.programs, anyClark = !place.test)
                        }
                    )
                    if (s.everything) {
                        if (f != null && f.keys > 0)
                            add(
                                Job("Delete ${plural(f.keys, "key")} in Credential Manager") {
                                    deleteKeys(keyTargets())
                                }
                            )
                        if (f != null && f.distro) add(Job("Remove the $DISTRO WSL distro") { unregisterDistro() })
                        add(
                            Job(if (f?.foreign == true) "Delete Clark's settings" else "Delete the data folder") {
                                s.logFile = null // the log goes with it
                                removeData(place)
                            }
                        )
                    }
                    // Last but the files: a failed step before it leaves the entry, so Uninstall can run again from
                    // Installed apps.
                    add(
                        Job("Remove the shortcut and the Installed apps entry") {
                            ps(unregisterScript(place), "Removing the Installed apps entry")
                        }
                    )
                    // Run from the setup's copy, nothing waits: a removal left for later could take a new install's
                    // files.
                    add(
                        Job("Remove program files") { w ->
                            previous.clear()
                            if (source != null) deleteAll(place.programs)
                            else {
                                removeAfterExit(place.programs, tell = !s.quiet)
                                w.label = "Program files: deleted when this window closes"
                            }
                            s.gone = !place.programs.exists()
                        }
                    )
                }
        }

    /** False at once while a run goes on (a second click): the steps never run twice side by side. */
    suspend fun start(): Boolean {
        if (s.busy) return false
        s.busy = true // before anything suspends
        try {
            if (s.flow == Flow.Update) {
                s.role = withContext(Dispatchers.IO) { machine.role() } // the button may come before prepare() ended
                undoable = previous.usable
                // An update that was cut short may have come as far as either.
                synced = previous.kept() != null
                entered = synced
                s.restored = false
                s.mixed = false
            }
            jobs = plan()
        } catch (e: Exception) {
            s.busy = false
            throw e
        }
        s.works.clear()
        jobs.forEach { s.works += Work(it.label) }
        s.elapsed = 0
        at = 0
        return steps()
    }

    /** Runs the steps from the one that failed (each is safe to run again), or all when they were undone. */
    suspend fun again(): Boolean = if (s.busy) false else if (at == 0) start() else steps()

    private suspend fun steps(): Boolean {
        s.screen = Screen.Working
        s.busy = true
        val began = System.currentTimeMillis()
        while (at < jobs.size) {
            val w = s.works[at]
            w.failed = false
            w.ms = null
            w.progress = null
            w.start = System.currentTimeMillis()
            s.say("[${at + 1}/${jobs.size}] ${w.label}")
            try {
                withContext(Dispatchers.IO) { jobs[at].run(w) }
            } catch (e: Exception) {
                w.failed = true
                val why = (e as? StepFailed)?.message ?: "${w.label} failed (${e::class.simpleName}): ${e.message}"
                s.say(why)
                if (s.flow == Flow.Update) {
                    s.mixed = at == 0 && (previous.kept() != null || !previous.usable)
                    // Paused is all it did: the window has Resume Clark for that, a quiet run nobody to press it.
                    if (undoable && (at > 0 || s.quiet || s.mixed)) undo(why)
                }
                s.elapsed += System.currentTimeMillis() - began
                s.busy = false
                s.screen = Screen.Failed
                return false
            }
            w.ms = System.currentTimeMillis() - w.start
            w.progress = null
            at++
        }
        if (s.flow == Flow.Update) withContext(Dispatchers.IO) { previous.clear() }
        s.elapsed += System.currentTimeMillis() - began
        s.busy = false
        s.screen = Screen.Done
        s.say("Done in ${duration(s.elapsed)}.")
        return true
    }

    /** An update that failed before the database changed: the old files, their environment and Clark's tasks again. */
    private suspend fun undo(why: String) =
        withContext(Dispatchers.IO) {
            val tasks = if (at == 0) TASKS else stopped.tasks // a pause that failed did not say which it disabled
            at = 0 // whatever comes of it, the next run starts over
            val version = previous.kept() ?: s.installed.orEmpty()
            try {
                previous.putBack()
                if (synced) s.role?.let { sync(it) }
                if (entered) runCatching { machine.register(version) }.onFailure { s.say("${it.message}") }
                previous.clear()
                s.mixed = false
                val n = if (tasks.isEmpty()) null else machine.resume(tasks, stopped.processes.coerceAtLeast(1))
                s.restored = true
                val runs =
                    when (n) {
                        null -> "."
                        0 -> ", but no Clark process has started yet."
                        else -> " and running."
                    }
                s.say("$why\nClark $version is back$runs")
            } catch (e: Exception) {
                s.say("$why\nPutting Clark $version back failed: ${e.message}")
            }
        }

    /** After an update that failed while pausing (no file changed): Clark's tasks enabled and started again. */
    suspend fun resume(): Boolean =
        withContext(Dispatchers.IO) {
            runCatching {
                if (!place.test && machine.resume(TASKS, 1) == 0)
                    throw StepFailed("No Clark process started within a minute.")
            }
                .onFailure { s.say(it.message ?: "Resuming Clark failed") }
                .isSuccess
        }

    /**
     * Starts the installed Clark (a fresh install: its first-run setup; an update: Open Clark). Not for a test install.
     */
    fun open() {
        releaseInstaller()
        if (!place.test) ProcessBuilder(place.exe.path).directory(place.programs).start()
    }

    /**
     * The entry's size with the environment, which setup made after the entry. Only where Clark was installed this way.
     */
    fun registerAgain() {
        if (!place.test && installedVersion(place) != null) register(place, s.version)
    }

    private suspend fun copy(w: Work) {
        val from =
            source ?: throw StepFailed("This Clark.exe is the installed one: run Clark-Setup-<version>.exe to install.")
        stopWindows(place.programs, anyClark = !place.test)
        copyProgram(from, place.programs, { w.progress = it }, s::say)
    }

    private fun pause(w: Work) {
        stopped = Stopped(0, emptyList()) // of this run, not of the one before it
        val paused = machine.pause()
        if (paused == null) {
            w.label = "Pause Clark: skipped in a test install"
            return
        }
        stopped = paused
        stopWindows(place.programs, anyClark = !place.test)
        val tasks =
            when (stopped.tasks.size) {
                0 -> "no task yet"
                1 -> "task disabled"
                else -> "${stopped.tasks.size} tasks disabled"
            }
        w.label = "Pause Clark: $tasks, ${plural(stopped.processes, "process", "processes")} stopped"
    }

    private suspend fun sync(role: String) {
        val i = place.install
        val args =
            listOf(i.uv, "sync", "--frozen", "--no-dev") +
                if (role == "device") listOf("--package", "clark-windows") else emptyList()
        machine.run(i.root, args, null, s::say)?.let { throw StepFailed(it) }
    }

    private suspend fun python(vararg args: String, input: String? = null) {
        machine
            .run(
                place.tree,
                listOf(place.install.python.path, *args),
                input?.let { Json.parseToJsonElement(it) },
                s::say,
            )
            ?.let { throw StepFailed(it) }
    }
}

private var installLock: FileLock? = null

/**
 * One installer at a time (as [handOff]'s ui.lock), held for this process's life. In `%TEMP%`: every folder of Clark's
 * own is deleted or mirrored by some flow, and a held file cannot be.
 */
fun lockInstaller(dir: File = File(System.getProperty("java.io.tmpdir"))): Boolean {
    val channel =
        FileChannel.open(File(dir, "Clark-install.lock").toPath(), StandardOpenOption.CREATE, StandardOpenOption.WRITE)
    installLock = runCatching { channel.tryLock() }.getOrNull() ?: return false.also { channel.close() }
    return true
}

/** Before Clark is started from here: an app that is not set up opens its setup, which takes this lock. */
fun releaseInstaller() {
    installLock?.let {
        it.release()
        it.channel().close()
    }
    installLock = null
}

/** `--quiet`: [work]'s exit code. An older version is refused before anything is touched: the window asks first. */
fun quietly(s: InstallerState, work: () -> Boolean): Int {
    if (s.older) {
        s.say("Clark ${s.installed} is newer than ${s.version}: open the installer to put the older one in.")
        return 1
    }
    return if (work()) 0 else 1
}

/**
 * `Clark.exe --install` / `--uninstall` [`--quiet`] [`--root <dir>`], or `--setup` (the app found this computer not set
 * up: the installer's setup steps alone, nothing copied); false for any other start (the app itself).
 */
fun installerMain(args: Array<String>): Boolean {
    val uninstall = "--uninstall" in args
    val setupOnly = "--setup" in args
    if (!uninstall && !setupOnly && "--install" !in args) return false
    if (!lockInstaller()) return true // another install, update or uninstall runs: its window is the one to use
    val place =
        Place(args.indexOf("--root").takeIf { it >= 0 && it + 1 < args.size }?.let { File(args[it + 1]).absoluteFile })
    val version = System.getProperty("jpackage.app-version") ?: "dev"
    // The app image this runs from: the setup's temporary copy (jpackage sets jpackage.app-path to the launcher).
    val source =
        System.getProperty("jpackage.app-path")
            ?.let { File(it).absoluteFile.parentFile }
            ?.takeIf { !it.path.equals(place.programs.path, ignoreCase = true) }
    // Ours only when the tree is there: the Clark Prototype wrote the same key over its own files (replaced as a fresh
    // install).
    val installed = installedVersion(place)?.takeIf { place.tree.isDirectory }
    val flow = if (uninstall) Flow.Uninstall else if (setupOnly || installed == null) Flow.Install else Flow.Update
    val s =
        InstallerState(flow, version, installed).apply {
            logFile = place.log
            quiet = "--quiet" in args
        }
    val installer = Installer(place, s, source)
    if (s.quiet) { // install, update, repair or uninstall keeping the data, without a window
        exitProcess(
            quietly(s) {
                installer.prepare()
                runBlocking { installer.start() }.also { ok -> if (ok && flow == Flow.Install) installer.open() }
            }
        )
    }
    installerWindow(installer, setupOnly)
    return true
}
