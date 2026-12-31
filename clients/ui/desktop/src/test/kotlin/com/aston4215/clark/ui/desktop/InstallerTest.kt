package com.aston4215.clark.ui.desktop

import com.aston4215.clark.ui.compareVersions
import java.io.File
import java.time.LocalDate
import kotlin.io.path.createTempDirectory
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonElement

class InstallerTest {
    private val tmp = createTempDirectory("clark-installer").toFile()

    @Test
    fun theDataFolderGoesWithItsReadOnlyFilesAndKeepsTheBackups() {
        val data = File(tmp, "data")
        val blob =
            File(data, "runtime\\voice-models\\compile-cache\\1.blob").apply {
                parentFile.mkdirs()
                writeText("x")
                setReadOnly()
            }
        val backup =
            File(data, "backups\\clark.dump.enc").apply {
                parentFile.mkdirs()
                writeText("b")
            }
        removeKeeping(data, File(data, "backups"))
        assertFalse(blob.exists())
        assertFalse(File(data, "runtime").exists())
        assertTrue(backup.exists())
    }

    @Test
    fun aWindowOfAnyClarkBuildIsEndedButNeverTheSetup() {
        val programs = File("C:\\Users\\o\\AppData\\Local\\Programs\\Clark")
        assertTrue(
            clarkWindow(
                "C:\\project\\clark\\clients\\ui\\desktop\\build\\compose\\binaries\\main\\exe\\Clark-0.1.0.exe",
                programs,
                true,
            )
        )
        assertTrue(clarkWindow("C:\\Elsewhere\\Clark.exe", programs, true))
        assertTrue(clarkWindow(File(programs, "runtime\\bin\\java.exe").path, programs, false))
        assertFalse(clarkWindow("C:\\Temp\\IXP000.TMP\\Clark-Setup-0.2.0.exe", programs, true))
        assertFalse(
            clarkWindow("C:\\Elsewhere\\Clark.exe", programs, false)
        ) // a test install never touches the real one
    }

    @Test
    fun theInstalledAppsEntryRunsTheUninstallerOfTheInstallItDescribes() {
        val real = uninstallValues(Place(), "0.2.0", 300_000, LocalDate.of(2026, 12, 20)).toMap()
        val exe = File(System.getenv("LOCALAPPDATA"), "Programs\\Clark\\Clark.exe").path
        assertEquals("Clark", real["DisplayName"])
        assertEquals("\"$exe\" --uninstall", real["UninstallString"])
        assertEquals("\"$exe\" --uninstall --quiet", real["QuietUninstallString"])
        assertEquals("20261220", real["InstallDate"])
        assertEquals(300_000, real["EstimatedSize"])
        assertTrue(Place().key.endsWith("\\Uninstall\\Clark"))

        val test = Place(File(tmp, "it's"))
        val values = uninstallValues(test, "0.2.0", 1).toMap()
        assertEquals("Clark (test)", values["DisplayName"])
        assertEquals("\"${test.exe.path}\" --uninstall --root \"${test.root!!.path}\"", values["UninstallString"])
        assertTrue(test.key.endsWith("\\Uninstall\\Clark.Test") && test.shortcut.parentFile == test.root)
        val script = registerScript(test, uninstallValues(test, "0.2.0", 1))
        assertTrue("-Name 'EstimatedSize' -Value 1 -PropertyType DWord" in script)
        assertTrue("'${test.exe.path.replace("'", "''")}'" in script) // a quote in the path is doubled
        // Run\Clark: written and removed for the real install only (a test install never starts at sign-in).
        assertTrue("\\Run' -Name 'Clark'" !in script && "\\Run' -Name 'Clark'" !in unregisterScript(test))
        val own = Place()
        assertTrue("-Value '\"${own.exe.path}\" --background'" in registerScript(own, emptyList()))
        assertTrue("\\Run' -Name 'Clark'" in unregisterScript(own))
    }

    @Test
    fun pausingFindsTheTasksAndCountsTheProcesses() {
        assertTrue(
            "Disable-ScheduledTask" in stopScript(remove = false) &&
                "Unregister-ScheduledTask" !in stopScript(remove = false)
        )
        assertTrue("Unregister-ScheduledTask" in stopScript(remove = true))
        assertTrue("'Clark Supervisor','Clark Device'" in stopScript(remove = true))
        val s = parseStopped("noise\n9|Clark Supervisor")
        assertEquals(9, s.processes)
        assertEquals(listOf("Clark Supervisor"), s.tasks)
        assertEquals(emptyList(), parseStopped("0|").tasks)
        assertEquals("0", resumeScript(emptyList(), 3)) // nothing was paused: nothing to start
        assertTrue("-ge 9" in resumeScript(listOf("Clark Supervisor"), 9))
    }

    @Test
    fun onlyClarksKeysButTheBackupKeyAreDeleted() {
        val list =
            """
            Currently stored credentials:

                Target: LegacyGeneric:target=clark.core
                Type: Generic
                User: db_url
                Local machine persistence

                Target: LegacyGeneric:target=service_key@clark.core
                Type: Generic
                User: service_key

                Target: LegacyGeneric:target=backup.key@clark.core
                Type: Generic
                User: backup.key

                Target: LegacyGeneric:target=google:me@example.com@clark.core
                Type: Generic

                Target: LegacyGeneric:target=stack.signing_key@clark
                Type: Generic
            """
                .trimIndent()
        assertEquals(
            listOf("clark.core", "service_key@clark.core", "google:me@example.com@clark.core"),
            clarkKeys(list),
        )
        assertEquals(
            emptyList(),
            clarkKeys(list.replace("User: db_url", "User: backup.key")).filter { it == "clark.core" },
        )
        // keyring keeps the newest key under the bare service: its name is on the User line (in any Windows language)
        assertEquals(
            setOf("db_url", "service_key", "backup.key", "google:me@example.com"),
            keyNames(list)
                .intersect(setOf("db_url", "service_key", "backup.key", "google:me@example.com", "tunnel.token")),
        )
        assertTrue("tunnel.token" in keyNames(list.replace("User: db_url", "User: tunnel.token")))
    }

    @Test
    fun theCopyMirrorsTheImageButKeepsTheEnvironment() {
        val image = File(tmp, "image").apply { File(this, "app\\resources\\clark\\core").mkdirs() }
        File(image, "Clark.exe").writeText("new")
        File(image, "app\\resources\\clark\\core\\a.py").writeText("a")
        val to = File(tmp, "Programs\\Clark")
        File(to, "app\\resources\\clark\\.venv\\Scripts").mkdirs()
        File(to, "app\\resources\\clark\\.venv\\Scripts\\python.exe").writeText("py")
        File(to, "app\\resources\\clark\\old.py").writeText("gone")
        File(to, "Clark.exe").writeText("old")
        val progress = mutableListOf<String>()
        kotlinx.coroutines.runBlocking { copyProgram(image, to, { progress += it }, {}) }
        assertEquals("new", File(to, "Clark.exe").readText())
        assertTrue(File(to, "app\\resources\\clark\\core\\a.py").isFile)
        assertFalse(File(to, "app\\resources\\clark\\old.py").exists()) // mirrored
        assertTrue(File(to, "app\\resources\\clark\\.venv\\Scripts\\python.exe").isFile) // excluded: never purged
        assertEquals("100%", progress.last())
    }

    @Test
    fun aChangedFileOfTheSameSizeAndTimeIsReplaced() {
        // The setup's zip gives every file one fixed time, and an edit can keep the size (clark.device ->
        // clark.common).
        val image = File(tmp, "new")
        val to = File(tmp, "old")
        for ((dir, text) in listOf(to to "old", image to "new")) {
            File(dir, "x.py").apply {
                parentFile.mkdirs()
                writeText(text)
                setLastModified(315_532_800_000)
            }
            Thread.sleep(50) // NTFS change times differ, as between two installs: robocopy's "modified" class
        }
        kotlinx.coroutines.runBlocking { copyProgram(image, to, {}, {}) }
        assertEquals("new", File(to, "x.py").readText())
    }

    @Test
    fun removeEverythingKeepsTheBackups() {
        val home = File(tmp, "Clark")
        val data = File(home, "data")
        File(data, "backups").mkdirs()
        File(data, "logs").mkdirs()
        File(data, "backups\\clark-1.dump.enc").writeText("b")
        File(data, "logs\\x.log").writeText("1234")
        File(home, "config.json").writeText("""{"data_dir": "${data.path.replace("\\", "\\\\")}"}""")
        assertEquals(data, Place(tmp).dataDir())
        assertEquals(4 + File(home, "config.json").length() + 1, sizeKeeping(home, File(home, "nothing")))
        assertEquals(4, sizeKeeping(data, File(data, "backups")))
        removeKeeping(data, File(data, "backups"))
        removeKeeping(home, File(data, "backups"))
        assertEquals(listOf("data"), home.list()!!.toList())
        assertEquals(listOf("backups"), data.list()!!.toList())
        val empty = File(tmp, "empty").apply { File(this, "a").mkdirs() }
        removeKeeping(empty, File(empty, "backups"))
        assertFalse(empty.exists())
    }

    /** Before 2026-12-28 setup took any folder, so one it did not make may hold the owner's own files. */
    @Test
    fun removeEverythingLeavesAFolderClarkDidNotMake() {
        fun install(name: String, data: File) =
            Place(File(tmp, name)).apply {
                home.mkdirs()
                File(home, "config.json").writeText("""{"data_dir": "${data.path.replace("\\", "\\\\")}"}""")
            }
        val mine =
            File(tmp, "Documents").apply {
                mkdirs()
                File(this, "thesis.docx").writeText("x")
            }
        val old = install("old", mine)
        removeData(old)
        assertTrue(File(mine, "thesis.docx").isFile)
        assertFalse(old.home.exists())

        val own = File(tmp, "clark-data")
        val new = Place(File(tmp, "new"))
        writeDataDir(own.path, new)
        File(own, "logs").mkdirs()
        File(own, "backups").mkdirs()
        File(own, "backups\\b.enc").writeText("b")
        removeData(new)
        assertEquals(listOf("backups"), own.list()!!.toList())
        assertEquals(
            "Not deleted: the folder D:\\d, which Clark did not make.",
            stays(Facts("D:\\d", 1, 2, distro = true, backups = true, foreign = true)),
        )
    }

    @Test
    fun newMigrationsAreTheFilesTheInstalledTreeLacks() {
        val new = File(tmp, "new")
        val old = File(tmp, "old")
        for ((tree, names) in
            listOf(new to listOf("1_a.sql", "2_b.sql", "3_c.sql", "notes.md"), old to listOf("1_a.sql"))) {
            File(tree, "supabase\\migrations").mkdirs()
            names.forEach { File(tree, "supabase\\migrations\\$it").writeText("") }
        }
        assertEquals(2, newMigrations(new, old))
        assertEquals(3, newMigrations(new, File(tmp, "none")))
    }

    @Test
    fun sizesAndListsReadAsTheBoardsWriteThem() {
        assertEquals("2.1 GB", bytes((2.1 * (1L shl 30)).toLong()))
        assertEquals("340 MB", bytes(340L shl 20))
        assertEquals("1 key", plural(1, "key"))
        assertEquals("9 processes", plural(9, "process", "processes"))
        assertEquals(
            "The data folder (2.1 GB), 14 keys in Credential Manager and the WSL database stay. Installing again picks them up.",
            kept(Facts("d", (2.1 * (1L shl 30)).toLong(), 14, true, false)),
        )
        assertEquals(
            "The data folder (12 KB) stays. Installing again picks them up.",
            kept(Facts("d", 12 shl 10, 0, false, false)),
        )
        assertEquals("%LOCALAPPDATA%\\Clark\\data", short(File(System.getenv("LOCALAPPDATA"), "Clark\\data")))
    }

    @Test
    fun oneInstallerRunsAtATime() {
        assertTrue(lockInstaller(tmp))
        assertFalse(lockInstaller(tmp))
        releaseInstaller()
        assertTrue(lockInstaller(tmp)) // Open Clark: the app that starts may need it
    }

    @Test
    fun eachFlowRunsItsSteps() {
        fun labels(flow: Flow, installed: String? = null, edit: InstallerState.() -> Unit = {}) =
            Installer(Place(tmp), InstallerState(flow, "0.2.0", installed).apply(edit), tmp).plan().map { it.label }
        assertEquals(listOf("Copy program files", "Add Clark to Start and Installed apps"), labels(Flow.Install))
        assertEquals(
            listOf(
                "Pause Clark",
                "Replace program files",
                "Sync the environment",
                "Apply 3 migrations",
                "Update the Installed apps entry",
                "Resume Clark",
            ),
            labels(Flow.Update, "0.1.0") {
                migrations = 3
                role = "main"
            },
        )
        assertEquals(
            listOf(
                "Pause Clark",
                "Replace program files",
                "Sync the environment",
                "Check the migrations",
                "Register the scheduled task again",
                "Update the Installed apps entry",
                "Resume Clark",
            ),
            labels(Flow.Update, "0.2.0") { role = "main" },
        ) // same version: Repair
        assertEquals(
            listOf(
                "Stop Clark and remove the scheduled tasks",
                "Remove the shortcut and the Installed apps entry",
                "Remove program files",
            ),
            labels(Flow.Uninstall),
        )
        assertEquals(
            listOf(
                "Stop Clark and remove the scheduled tasks",
                "Delete 14 keys in Credential Manager",
                "Remove the clark-db WSL distro",
                "Delete the data folder",
                "Remove the shortcut and the Installed apps entry",
                "Remove program files",
            ),
            labels(Flow.Uninstall) {
                everything = true
                facts = Facts("d", 1, 14, true, false)
            },
        )
        assertEquals(
            "Replaces the program files and syncs the environment.",
            updateText(
                InstallerState(Flow.Update, "0.2.0", "0.1.0").apply {
                    role = "device"
                    migrations = 3
                }
            ),
        )
        // Only what this computer has: no migrations on a device, nothing but the files where setup never finished.
        assertEquals(
            listOf(
                "Pause Clark",
                "Replace program files",
                "Sync the environment",
                "Update the Installed apps entry",
                "Resume Clark",
            ),
            labels(Flow.Update, "0.1.0") { role = "device" },
        )
        assertEquals(
            listOf("Pause Clark", "Replace program files", "Update the Installed apps entry"),
            labels(Flow.Update, "0.1.0"),
        )
    }

    @Test
    fun theRoleIsTheTasksElseTheOneSetupWrote() {
        assertEquals("main", roleOf(listOf("Clark Supervisor", "Clark Device"), "device"))
        assertEquals("device", roleOf(listOf("Clark Device"), null))
        assertEquals("main", roleOf(emptyList(), "main\n")) // the task was deleted: Repair puts it back
        assertEquals(null, roleOf(emptyList(), null))
    }

    @Test
    fun clarkIsRunningOnlyWhenItAnswered() {
        fun words(edit: InstallerState.() -> Unit) =
            doneWords(
                InstallerState(Flow.Update, "0.2.0", "0.1.0").apply {
                    elapsed = 9_000
                    edit()
                }
            )
        assertEquals(
            "Clark 0.2.0 is running" to "Updated in 9 s. 9 processes are back.",
            words {
                back = 9
                answers = true
            },
        )
        assertEquals(
            "Clark 0.2.0 is installed" to "Updated in 9 s. 3 processes are back, but Clark does not answer yet.",
            words { back = 3 },
        )
        assertEquals(
            "Clark 0.2.0 is installed" to
                "Updated in 9 s. No Clark process has started yet. Windows tries again every minute.",
            words { back = 0 },
        )
        assertEquals("Clark 0.2.0 is installed" to "Updated in 9 s.", words {}) // no task was paused
    }

    @Test
    fun clarkIsUninstalledOnlyWhenItsFolderIsGone() {
        val s = InstallerState(Flow.Uninstall, "0.2.0", "0.2.0")
        assertEquals("Close to finish", goneWords(s).first)
        assertTrue("when you close this window" in goneWords(s).second)
        s.gone = true
        assertEquals("Clark is uninstalled", goneWords(s).first)
        val dir = File(tmp, "Programs\\Clark")
        val gone = File(tmp, "Programs\\Clark.removing-1")
        assertTrue(
            "Test-Path" in removalScript(dir, gone, listOf(7), tell = true) &&
                "Popup" in removalScript(dir, gone, listOf(7), tell = true)
        )
        assertFalse("Popup" in removalScript(dir, gone, listOf(7), tell = false)) // --quiet asks nobody
    }

    @Test
    fun anOlderVersionIsNotAnUpdate() {
        assertTrue(
            compareVersions("0.9.2", "0.10.0") < 0 &&
                compareVersions("1.0", "1.0.0") == 0 &&
                compareVersions("0.10.1", "0.10") > 0
        )
        assertTrue(InstallerState(Flow.Update, "0.9.2", "0.10.0").older)
        assertFalse(
            InstallerState(Flow.Update, "0.10.0", "0.9.2").older ||
                InstallerState(Flow.Update, "0.10.0", "0.10.0").older
        )
        assertFalse(InstallerState(Flow.Install, "0.1.0").older)
    }

    @Test
    fun aSecondClickStartsNoSecondRun() = runBlocking {
        val s =
            InstallerState(Flow.Install, "0.2.0").apply {
                busy = true
                screen = Screen.Setup
            } // a run is on its way
        val installer = Installer(Place(tmp), s, null) // no source: a run would fail at its first step
        assertFalse(installer.start() || installer.again())
        assertEquals(Screen.Setup to 0, s.screen to s.works.size)
        s.busy = false
        assertFalse(installer.start())
        assertEquals(Screen.Failed to false, s.screen to s.busy)
    }

    /** An update of 0.1.0 to 0.2.0 under [tmp]; the tasks, Python and the registry are [Fake]. */
    private inner class Fake(place: Place, val role: String, var fail: String? = null) : Machine(place) {
        val did = mutableListOf<String>()
        val entries = mutableListOf<String>()

        private fun act(what: String) {
            did += what
            if (what == fail) throw StepFailed("$what broke")
        }

        override fun role() = role

        override fun pause() = Stopped(3, listOf("Clark Supervisor")).also { act("pause") }

        override fun resume(tasks: List<String>, expect: Int): Int {
            did += "resume $tasks"
            return 0 // none has started yet: nothing asks this computer's ui-api
        }

        override fun register(version: String) {
            entries += version
            act("register")
        }

        override suspend fun run(root: File, command: List<String>, input: JsonElement?, say: (String) -> Unit) =
            (if ("sync" in command) "sync ${File(root, "v.py").readText()}" else command.last()).let {
                did += it
                if (it == fail) "$it broke" else null
            }
    }

    private val at = "app\\resources\\clark"

    private fun write(root: File, vararg files: Pair<String, String>) = files.forEach { (path, text) ->
        File(root, path).apply {
            parentFile.mkdirs()
            writeText(text)
            setLastModified(315_532_800_000) // the setup's zip gives every file one time
        }
    }

    /** The installed 0.1.0 with its environment and data, and the image of 0.2.0. */
    private fun installed(name: String): Pair<Place, File> {
        val place = Place(File(tmp, name))
        write(place.programs, "Clark.exe" to "old", "$at\\v.py" to "old", "$at\\gone.py" to "old")
        write(place.programs, "$at\\.venv\\x" to "env", "$at\\data\\d" to "data")
        val image = File(tmp, "$name-image")
        write(image, "Clark.exe" to "new", "$at\\v.py" to "new", "$at\\added.py" to "new")
        return place to image
    }

    private fun update(place: Place, image: File, fake: Fake, quiet: Boolean = false) =
        Installer(place, InstallerState(Flow.Update, "0.2.0", "0.1.0").also { it.quiet = quiet }, image, fake)

    private fun assertVersion(place: Place, version: String) {
        assertEquals(version, File(place.programs, "Clark.exe").readText())
        assertEquals(version, File(place.tree, "v.py").readText())
        assertEquals(version == "old", File(place.tree, "gone.py").exists())
        assertEquals(version == "new", File(place.tree, "added.py").exists())
        assertEquals("env" to "data", File(place.tree, ".venv\\x").readText() to File(place.tree, "data\\d").readText())
    }

    @Test
    fun anUpdateThatFailsBeforeTheDatabasePutsTheOldClarkBack() = runBlocking {
        val (place, image) = installed("sync")
        val fake = Fake(place, "main", "sync new")
        val installer = update(place, image, fake)
        assertFalse(installer.start())
        assertVersion(place, "old")
        val resumed = "resume [Clark Supervisor]"
        assertEquals(listOf("pause", "sync new", "sync old", resumed), fake.did)
        assertEquals(Screen.Failed to true, installer.s.screen to installer.s.restored)
        assertTrue(installer.s.last.startsWith("sync new broke\nClark 0.1.0 is back"))
        assertFalse(place.previous.exists())
        // Run again: everything, from the start.
        fake.fail = null
        fake.did.clear()
        assertTrue(installer.again())
        assertVersion(place, "new")
        assertEquals(listOf("pause", "sync new", "migrate", "register", resumed), fake.did)
        assertFalse(place.previous.exists() || installer.s.restored)
    }

    @Test
    fun aCopyThatFailsPutsTheOldFilesBack() = runBlocking {
        val (place, image) = installed("copy")
        val fake = Fake(place, "device")
        java.io.RandomAccessFile(File(image, "$at\\v.py"), "rw").use { held ->
            held.channel.lock().use { assertFalse(update(place, image, fake).start()) }
        }
        assertVersion(place, "old")
        assertEquals(listOf("pause", "resume [Clark Supervisor]"), fake.did) // the environment was not touched
    }

    @Test
    fun anInstalledFileInUseDoesNotStopThePutBack() = runBlocking {
        val (place, image) = installed("held")
        val fake = Fake(place, "main")
        val installer = update(place, image, fake)
        java.nio.channels.FileChannel.open(
                place.exe.toPath(),
                java.nio.file.StandardOpenOption.READ,
                com.sun.nio.file.ExtendedOpenOption.NOSHARE_WRITE,
                com.sun.nio.file.ExtendedOpenOption.NOSHARE_DELETE,
            )
            .use { assertFalse(installer.start()) }
        assertVersion(place, "old") // v.py was replaced by one of the same size and time
        assertEquals(listOf("pause", "resume [Clark Supervisor]"), fake.did)
        assertTrue(installer.s.restored)
    }

    @Test
    fun anUpdateCutShortAfterItsSyncGivesTheOldEnvironmentBackToo() = runBlocking {
        val (place, image) = installed("env")
        Previous(place).keep("0.1.0")
        write(place.programs, "Clark.exe" to "new", "$at\\v.py" to "new") // and synced: the power went here
        File(image, "Clark.exe").delete()
        val fake = Fake(place, "main")
        java.io.RandomAccessFile(File(image, "$at\\v.py"), "rw").use { held ->
            held.channel.lock().use { assertFalse(update(place, image, fake).start()) }
        }
        assertVersion(place, "old")
        assertEquals(listOf("pause", "sync old", "register", "resume [Clark Supervisor]"), fake.did)
    }

    @Test
    fun aPauseThatFailsOverAnUpdateCutShortNeverStartsTheMix() = runBlocking {
        val (place, image) = installed("mix")
        Previous(place).keep("0.1.0")
        write(place.programs, "Clark.exe" to "new")
        val fake = Fake(place, "main", "pause")
        val s = update(place, image, fake).also { assertFalse(it.start()) }.s
        assertVersion(place, "old")
        assertEquals(listOf("pause", "sync old", "register", "resume $TASKS"), fake.did)
        assertEquals(null to false, pausedLine(s) to canResume(s))

        // Cut in the migration step: nothing goes back, and the new files may be newer than the database.
        Previous(place).databaseBegins()
        val later = Fake(place, "main", "pause")
        val t = update(place, image, later).also { assertFalse(it.start()) }.s
        assertEquals(listOf("pause"), later.did)
        assertEquals(null to false, pausedLine(t) to canResume(t))

        // Nothing was cut: as ever.
        val (whole, new) = installed("whole")
        val u = update(whole, new, Fake(whole, "main", "pause")).also { assertFalse(it.start()) }.s
        assertEquals("No file was changed: Resume Clark starts it again." to true, pausedLine(u) to canResume(u))
    }

    @Test
    fun aPutBackThatFailsAfterThePauseDidOffersNoResume() = runBlocking {
        val (place, image) = installed("stuck")
        Previous(place).keep("0.1.0")
        write(place.programs, "Clark.exe" to "new")
        val fake = Fake(place, "main", "pause")
        java.io.RandomAccessFile(place.exe, "rw").use { held ->
            held.channel.lock().use {
                val s = update(place, image, fake).also { i -> assertFalse(i.start()) }.s
                assertEquals(null to false, pausedLine(s) to canResume(s))
            }
        }
        assertEquals(listOf("pause"), fake.did)
    }

    @Test
    fun theInstalledAppsEntrySaysTheOldVersionAgain() = runBlocking {
        val (place, image) = installed("entry")
        val fake = Fake(place, "device", "register")
        assertFalse(update(place, image, fake).start())
        assertVersion(place, "old")
        assertEquals(listOf("0.2.0", "0.1.0"), fake.entries)
        // Cut in that step: this run finds the new version in the entry, and only the kept copy knows better.
        Previous(place).keep("0.1.0")
        val s = InstallerState(Flow.Update, "0.2.0", "0.2.0")
        val next = Fake(place, "device", "sync new")
        assertFalse(Installer(place, s, image, next).start())
        assertEquals(listOf("0.1.0"), next.entries)
        assertTrue("Clark 0.1.0 is back" in s.last)
    }

    @Test
    fun onceTheDatabaseStepBeganNoOldFileComesBack() = runBlocking {
        val (place, image) = installed("migrate")
        val fake = Fake(place, "main", "migrate")
        val first = update(place, image, fake)
        assertFalse(first.start())
        assertVersion(place, "new")
        assertEquals(listOf("pause", "sync new", "migrate"), fake.did) // paused, as the view says
        assertFalse(first.s.restored)
        // The window was closed and a later update fails sooner: these files never ran on this database either.
        val later = Fake(place, "main", "sync new")
        assertFalse(update(place, image, later, quiet = true).start())
        assertVersion(place, "new")
        assertEquals(listOf("pause", "sync new"), later.did)
        fake.fail = null
        assertTrue(first.again())
        assertFalse(place.previous.exists())
    }

    @Test
    fun anUpdateCutShortLeavesTheWholeOldFilesToTheNextOne() = runBlocking {
        val (place, image) = installed("cut")
        Previous(place).keep("0.1.0")
        write(place.programs, "Clark.exe" to "new") // the power went here
        assertFalse(update(place, image, Fake(place, "device", "register")).start())
        assertVersion(place, "old")
        // A copy that was itself cut short is not put back.
        write(place.previous, "files\\Clark.exe" to "half")
        assertFalse(update(place, image, Fake(place, "device", "sync new")).start())
        assertVersion(place, "old")
    }

    @Test
    fun aQuietUpdateThatCannotPauseStartsClarkAgain() = runBlocking {
        val (place, image) = installed("pause")
        val quiet = Fake(place, "main", "pause")
        assertFalse(update(place, image, quiet, quiet = true).start())
        assertEquals(listOf("pause", "resume $TASKS"), quiet.did)
        val window = Fake(place, "main", "pause") // it has the button Resume Clark
        assertFalse(update(place, image, window).start())
        assertEquals(listOf("pause"), window.did)
        assertVersion(place, "old")
    }

    @Test
    fun aQuietRunRefusesAnOlderVersionBeforeItTouchesAnything() {
        var ran = 0
        fun run(installed: String, ok: Boolean) =
            InstallerState(Flow.Update, "0.9.2", installed).let {
                it to
                    quietly(it) {
                        ran++
                        ok
                    }
            }
        val (s, code) = run("0.10.0", ok = true)
        assertEquals(1 to 0, code to ran)
        assertEquals("Clark 0.10.0 is newer than 0.9.2: open the installer to put the older one in.", s.last)
        assertEquals(
            listOf(0, 0, 1),
            listOf(run("0.9.1", true), run("0.9.2", true), run("0.9.1", false)).map { it.second },
        )
        assertEquals(3, ran)
    }

    @Test
    fun removeEverythingNamesWhatItLeaves() {
        assertEquals("", stays(Facts("D:\\d", 1, 2, distro = true, backups = false)))
        assertEquals(
            "Not deleted: the backups in D:\\d\\backups; backup.key in Credential Manager, which opens them; " +
                "your Hosted project b.supabase.co with all its data.",
            stays(Facts("D:\\d", 1, 2, distro = false, backups = true, hosted = "b.supabase.co", backupKey = true)),
        )
        val s =
            InstallerState(Flow.Uninstall, "0.2.0", "0.2.0").apply {
                everything = true
                gone = true
                facts = Facts("D:\\d", 1, 2, distro = false, backups = false, hosted = "b.supabase.co")
            }
        assertEquals(
            "Clark's data and keys on this computer were deleted. Not deleted: your Hosted project b.supabase.co with all its data.",
            goneWords(s).second,
        )
    }

    @Test
    fun whatCannotBeUndoneAsksFirst() {
        fun update(installed: String, edit: InstallerState.() -> Unit = {}) =
            InstallerState(Flow.Update, "0.9.2", installed).apply(edit)
        assertTrue(asksFirst(update("0.10.0")))
        assertFalse(asksFirst(update("0.10.0") { screen = Screen.Confirm })) // confirmed
        assertFalse(asksFirst(update("0.9.1")) || asksFirst(update("0.9.2")))
        assertTrue(
            update("0.9.2").repair && !update("0.10.0").repair && !update("0.9.1").repair
        ) // Repair only puts back the installed version
        assertTrue(asksFirst(InstallerState(Flow.Uninstall, "0.9.2", "0.9.2").apply { everything = true }))
        assertFalse(asksFirst(InstallerState(Flow.Uninstall, "0.9.2", "0.9.2")))
    }
}
