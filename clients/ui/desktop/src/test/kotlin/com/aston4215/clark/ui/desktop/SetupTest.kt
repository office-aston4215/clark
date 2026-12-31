package com.aston4215.clark.ui.desktop

import com.aston4215.clark.ui.TUNNEL_URL
import java.io.File
import kotlin.io.path.createTempDirectory
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlin.time.Duration
import kotlin.time.Duration.Companion.milliseconds
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withTimeout
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

private const val HOST = "clark.example.com/abcdefghij"
private const val KEEP = """address {"move":false}"""
private const val MOVE = """address {"move":true}"""

class SetupTest {
    @Test
    fun theDataFolderIsWrittenOnceAndKeepsTheOtherFields() {
        val place = Place(createTempDirectory().toFile())
        val chosen = File(place.root, "clark-data")
        val config =
            File(place.home, "config.json").apply {
                parentFile.mkdirs()
                writeText("""{"mode":"local","api_url":"a","auth_url":"b"}""")
            }
        writeDataDir(chosen.path, place)
        assertTrue(config.readText().contains("\"mode\":\"local\""))
        writeDataDir("E:\\other", place) // never moved again: the data is there
        assertEquals(chosen, place.dataDir())
        config.writeText("not json")
        assertTrue(runCatching { writeDataDir("E:\\other", place) }.isFailure) // never overwritten
    }

    @Test
    fun aFolderWithOtherFilesIsNotTakenAsTheDataFolder() {
        val tmp = createTempDirectory().toFile()
        val mine =
            File(tmp, "Documents").apply {
                mkdirs()
                File(this, "thesis.docx").writeText("x")
            }
        val place = Place(File(tmp, "a"))
        val refused = runCatching { writeDataDir(mine.path, place) }.exceptionOrNull()
        assertTrue("empty" in refused?.message.orEmpty())
        assertFalse(File(place.home, "config.json").exists())
        assertEquals(listOf("thesis.docx"), mine.list()!!.toList())
        // Clark's own: what an uninstall left, and the data of the checkout it takes over.
        val left = File(tmp, "left").apply { File(this, "backups").mkdirs() }
        writeDataDir(left.path, place)
        assertEquals(left, place.dataDir())
        val checkout = File(tmp, "checkout").apply { File(this, "data\\blobs").mkdirs() }
        val other = Place(File(tmp, "b"))
        writeDataDir(File(checkout, "data").path, other, checkout.path)
        assertTrue(other.ownsData())
    }

    @Test
    fun setupStartsFromWhatThisComputerHolds() {
        val fresh = File("C:\\fresh")
        val s = SetupState().apply { fill(JsonObject(emptyMap()), fresh) }
        assertEquals("C:\\fresh", s.dataDir)
        assertFalse(s.hosted || s.dataFixed)
        s.checkout = "C:\\clark"
        s.fill(JsonObject(emptyMap()), fresh)
        assertEquals(File("C:\\clark", "data").path, s.dataDir)
        s.fill(
            Json.parseToJsonElement("""{"mode":"hosted","api_url":"https://b.supabase.co","data_dir":"D:\\d"}""")
                .jsonObject,
            fresh,
        )
        assertEquals("https://b.supabase.co" to "D:\\d", s.apiUrl to s.dataDir)
        assertTrue(s.hosted && s.dataFixed)
    }

    @Test
    fun continueSaysWhatItWaitsFor() {
        val s =
            SetupState().apply {
                dataDir = "C:\\d"
                authUrl = ""
            }
        assertTrue("sign-in project" in s.databaseProblem()!!) // a build without the baked URL
        s.authUrl = "https://a.supabase.co/"
        assertEquals(null, s.databaseProblem())
        s.dataDir = "data"
        assertTrue("full path" in s.databaseProblem()!!)
        s.dataDir = "C:\\d"
        s.hosted = true
        s.apiUrl = "https://b.example.com"
        assertTrue("supabase.co" in s.databaseProblem()!!)
        s.apiUrl = "https://a.supabase.co"
        assertTrue("different" in s.databaseProblem()!!)
        s.apiUrl = "https://b.supabase.co"
        assertTrue("access token" in s.databaseProblem()!!)
        s.accessToken = "t"
        assertTrue("password" in s.databaseProblem()!!)
        s.dbPassword = "p"
        assertTrue("service role key" in s.databaseProblem()!!)
        s.serviceKey = "k"
        assertEquals(null, s.databaseProblem())
        s.dbPassword = ""
        s.serviceKey = ""
        s.stored = setOf("db_url", "service_key")
        assertTrue("password" in s.databaseProblem()!!) // stored, but for another project
        s.storedApi = "https://b.supabase.co"
        assertEquals(null, s.databaseProblem())
    }

    @Test
    fun theRoleStepSaysWhatTheCheckFound() {
        val s = SetupState().apply { dataDir = "D:\\d" }
        assertTrue("Checking" in foundText(s))
        s.checked = true
        assertTrue("not set up" in foundText(s))
        s.dataFixed = true
        assertTrue("D:\\d" in foundText(s))
        s.checkout = "C:\\clark"
        assertTrue("C:\\clark" in foundText(s))
    }

    @Test
    fun setupLinesSayWhatHappened() {
        assertEquals("[2/5] Starting" to null, setupLine("""{"step": "Starting", "i": 2, "n": 5}"""))
        assertEquals("Failed: no" to false, setupLine("""{"error": "no"}"""))
        assertEquals("Done." to true, setupLine("""{"done": true}"""))
        assertEquals("Add keys" to true, setupLine("""{"done": true, "next": "Add keys"}"""))
        assertEquals("plain output" to null, setupLine("plain output"))
    }

    @Test
    fun theLogLineIsShownAsItsText() {
        assertEquals("Reading…", logText("""{"log": "Reading…"}"""))
        assertEquals("exit code 1", logText("""{"error": "exit code 1"}"""))
        assertEquals("Starting", logText("""{"step": "Starting", "i": 2, "n": 5}"""))
        assertEquals("Done.", logText("""{"done": true}"""))
        for (kept in listOf("plain output", "{not json", """{"other": 1}""", "Failed: a\n{b}")) assertEquals(
            kept,
            logText(kept),
        )
        val s = SetupState()
        s.line("""{"log": "Fetching"}""")
        s.line("""{"progress": 0.4}""") // the row's bar shows it
        assertEquals("""{"log": "Fetching"}""", s.last)
        assertEquals(2, s.log.size) // Copy log keeps every line as written
    }

    @Test
    fun continueWaitsForAnswersSetupAccepts() {
        val s = SetupState()
        s.email = "o@x"
        s.password = "p"
        assertFalse(s.signInOk()) // the code
        s.totp = "24816"
        assertFalse(s.signInOk()) // all six digits
        s.totp = "248163"
        assertTrue(s.signInOk())
    }

    @Test
    fun theInstallerRunsEveryStepButTheSignInAndTheAppOnlyThatOne() {
        val installer = SetupState(part = Part.Installer)
        assertEquals(listOf(Step.Role, Step.Database, Step.Secrets, Step.Install), installer.steps())
        installer.choice = "device"
        assertEquals(listOf(Step.Role, Step.Install), installer.steps())
        val app = SetupState(part = Part.App)
        assertEquals(Step.SignIn, app.step)
        assertEquals(listOf(Step.SignIn, Step.Address, Step.Done), app.steps())
        app.choice = "device"
        assertEquals(listOf(Step.Connect, Step.SignIn, Step.Done), app.steps())
    }

    @Test
    fun aDeviceOnlyComputerNeverStartsAModuleItDoesNotHave() {
        val s =
            SetupState(part = Part.App).apply {
                choice = "device"
                email = "o@x"
                password = "p"
                totp = "248163"
            }
        fun modules() = listOf(signInStep("python.exe", s), taskStep("python.exe", s)).map { it.second[2] }
        assertEquals(listOf("clark.device.setup", "clark.device.setup"), modules())
        val answers = signInStep("python.exe", s).third!!.jsonObject
        assertTrue("url" in answers && "role" !in answers)
        s.choice = "main" // its sign-in also stores the owner in the database
        assertEquals(listOf("clark.setup", "clark.device.setup"), modules())
    }

    /** The app's setup on a computer whose commands only answer: [fails] says what a command (its name) fails with. */
    private class FakeSetup(role: String = "main", waits: List<Duration> = emptyList()) {
        val place = Place(createTempDirectory().toFile()).also { it.home.mkdirs() }
        val ran = mutableListOf<String>()
        val fails = mutableMapOf<String, String>()
        val s =
            SetupState(part = Part.App).apply {
                choice = role
                email = "o@x"
                password = "p"
                totp = "248163"
            }
        val driver =
            SetupDriver(
                Installation(place.home, "uv", installed = false),
                s,
                CoroutineScope(SupervisorJob() + Dispatchers.Default),
                place,
                waits = waits,
                run = { _, command, input, out ->
                    val name = command.last()
                    ran += if (name == "address") "address $input" else name
                    fails[name]
                        ?: run {
                            out(if (name == "address") """{"done": true, "host": "$HOST"}""" else """{"done": true}""")
                            null
                        }
                },
            )

        suspend fun settle() =
            withTimeout(10_000) {
                do delay(50) while (s.busy)
            }

        fun marked() = addressPending(place).isFile
    }

    @Test
    fun theFirstSignInGetsTheAddressBeforeClarkStarts() =
        runBlocking<Unit> {
            FakeSetup().run {
                driver.actions.next()
                settle()
                assertEquals(listOf("signin", KEEP, "task"), ran)
                assertEquals(Step.Done to HOST, s.step to s.host)
                assertFalse(marked())
            }
            FakeSetup("device").run {
                driver.actions.next()
                settle()
                assertEquals(listOf("signin", "task"), ran)
                assertEquals(Step.Done to null, s.step to s.host)
            }
        }

    @Test
    fun aFailedAddressRunsAgainWithoutTheSignIn() =
        runBlocking<Unit> {
            FakeSetup().run {
                fails["address"] = "Failed: Cannot reach the address service (ConnectError)."
                driver.actions.next()
                settle()
                assertEquals(Step.Address, s.step)
                assertTrue(s.failed && !s.otherMainPc && marked())
                fails.clear()
                driver.actions.runAgain()
                settle()
                assertEquals(listOf("signin", KEEP, KEEP, "task"), ran)
                assertEquals(Step.Done, s.step)
                assertFalse(marked())
            }
        }

    @Test
    fun aStartAfterQuittingAtTheAddressNeedsNoNewCode() =
        runBlocking<Unit> {
            FakeSetup().run {
                addressPending(place).writeText("")
                driver.prepare()
                assertEquals(Step.SignIn, s.step) // never signed in here
                File(place.home, "device.json").writeText("{}")
                fails["address"] = "Failed: no network"
                driver.prepare()
                settle()
                assertEquals(Step.Address to true, s.step to s.failed)
                fails.clear()
                driver.actions.runAgain()
                settle()
                assertEquals(listOf(KEEP, KEEP, "task"), ran)
                assertEquals(Step.Done to HOST, s.step to s.host)
                assertFalse(marked())
            }
            FakeSetup().run { // its session ended meanwhile
                addressPending(place).writeText("")
                File(place.home, "device.json").writeText("{}")
                fails["address"] = "Failed: signed_out: Sign in on this computer first."
                driver.prepare()
                settle()
                assertEquals(Step.SignIn to false, s.step to s.failed)
            }
        }

    @Test
    fun aMarkedStartWaitsForTheNetwork() =
        runBlocking<Unit> {
            FakeSetup(waits = listOf(300.milliseconds, 300.milliseconds)).run {
                addressPending(place).writeText("")
                fails["address"] = "Failed: no network"
                driver.resume()
                delay(150)
                assertEquals(listOf(KEEP) to false, ran.toList() to s.failed)
                fails.clear()
                withTimeout(10_000) { while (s.step != Step.Done) delay(50) }
                assertEquals(listOf(KEEP, KEEP, "task"), ran)
                assertFalse(marked())
            }
            FakeSetup(waits = listOf(10.milliseconds)).run {
                addressPending(place).writeText("")
                fails["address"] = "Failed: main_pc_exists: this account already has a Main PC."
                driver.resume()
                withTimeout(10_000) { while (!s.failed) delay(50) }
                delay(100)
                assertEquals(listOf(KEEP), ran) // a question, not a failure to wait out
            }
        }

    @Test
    fun anotherMainPcIsAskedAboutAndOnlyYesMoves() =
        runBlocking<Unit> {
            FakeSetup().run {
                fails["address"] = "Failed: main_pc_exists: this account already has a Main PC."
                driver.actions.next()
                settle()
                assertTrue(s.otherMainPc)
                fails.clear()
                driver.actions.move()
                settle()
                assertEquals(listOf("signin", KEEP, MOVE, "task"), ran)
                assertFalse(s.otherMainPc)
            }
        }

    @Test
    fun laterStartsTheTaskAndLeavesTheMark() =
        runBlocking<Unit> {
            FakeSetup().run {
                fails["address"] = "Failed: no network"
                driver.actions.next()
                settle()
                driver.actions.later()
                settle()
                assertEquals(listOf("signin", KEEP, "task"), ran)
                assertTrue(marked())
                assertEquals(Step.Done to null, s.step to s.host)
            }
        }

    @Test
    fun aMarkedStartTriesOnceAndRestartsTheTask() =
        runBlocking<Unit> {
            FakeSetup().run {
                addressPending(place).writeText("")
                fails["address"] = "Failed: no network"
                driver.resume()
                settle()
                assertEquals(listOf(KEEP), ran)
                assertTrue(marked() && s.failed)
                driver.actions.later() // Clark runs already: nothing to start
                settle()
                assertEquals(listOf(KEEP), ran)
                assertEquals(Step.Done, s.step)
                fails.clear()
                driver.resume()
                settle()
                assertEquals(listOf(KEEP, KEEP, "task"), ran)
                assertFalse(marked())
            }
        }

    @Test
    fun aTaskThatDoesNotStartIsTriedAgainAlone() =
        runBlocking<Unit> {
            FakeSetup().run {
                fails["task"] = "Failed: Registering Clark Supervisor failed"
                driver.actions.next()
                settle()
                assertTrue(s.failed && s.host == HOST)
                fails.clear()
                driver.actions.runAgain()
                settle()
                assertEquals(listOf("signin", KEEP, "task", "task"), ran)
            }
        }

    @Test
    fun aFailedCommandSaysItsErrorAndTheToolsOwnLastLine() =
        runBlocking<Unit> {
            val dir = createTempDirectory().toFile()
            fun script(name: String, vararg lines: String) =
                listOf("cmd.exe", "/c", File(dir, name).apply { writeText(lines.joinToString("\r\n") { "@$it" }) }.path)
            val seen = mutableListOf<String>()
            assertEquals(
                "Failed: Step failed\nDocker did not start",
                runSetup(
                    dir,
                    script("a.cmd", "echo Docker did not start", """echo {"error": "Step failed"}""", "exit /b 1"),
                ) {
                    seen += it
                },
            )
            assertEquals(2, seen.size)
            assertEquals(
                "Failed: no such project",
                runSetup(dir, script("b.cmd", "echo no such project", "exit /b 3")) {},
            )
            assertEquals(null, runSetup(dir, script("c.cmd", "echo fine")) {})
        }

    @Test
    fun aCommandThatCannotStartFailsTheStepInsteadOfLeavingItBusy() =
        runBlocking<Unit> {
            val tmp = createTempDirectory().toFile()
            val s = SetupState(part = Part.Installer).apply { choice = "device" }
            val d =
                SetupDriver(
                    Installation(tmp, File(tmp, "no-uv.exe").path, installed = false),
                    s,
                    CoroutineScope(SupervisorJob() + Dispatchers.Default),
                    Place(tmp),
                ) // its log goes under tmp
            s.spent = 5
            d.actions.next() // Role: a device installs at once
            withTimeout(10_000) { while (s.busy) delay(20) }
            assertTrue(s.failed && s.works.single().failed)
            assertTrue("no-uv.exe" in s.problem.orEmpty())
            assertTrue(s.spent >= 5) // added up over every run
        }

    @Test
    fun aSignedInComputerWithoutItsTaskIsNotSetUp() {
        val tmp = createTempDirectory().toFile()
        val install = Installation(tmp, "uv", installed = false)
        install.python.apply { parentFile.mkdirs() }.writeText("")
        val linked = File(tmp, "device.json").apply { writeText("{}") }
        // no such python: as offline, device.json then counts as signed in
        fun setUp(tasks: List<String>) = PythonTokens(File(tmp, "none.exe").path, linked) { tasks }.isSetUp(install)
        assertTrue(setUp(listOf("Clark Device")))
        assertFalse(setUp(emptyList())) // the first sign-in failed at its task, or an uninstall removed it
    }

    @Test
    fun aSetupThatStartsAgainIsNotFinished() =
        runBlocking<Unit> {
            val tmp = createTempDirectory().toFile()
            val place = Place(tmp)
            roleFile(place).apply { parentFile.mkdirs() }.writeText("main") // from an install before
            val s = SetupState(part = Part.Installer)
            SetupDriver(Installation(tmp, "uv", installed = false), s, this, place).actions.next()
            assertEquals(Step.Database, s.step)
            assertFalse(roleFile(place).exists()) // written again by the last step
        }

    @Test
    fun aDeviceOnlyComputerLooksForItsMainPcOnce() =
        runBlocking<Unit> {
            val place = Place(createTempDirectory().toFile())
            suspend fun prepared() =
                SetupState(part = Part.App).also {
                    SetupDriver(Installation(place.home, "uv", installed = false), it, this, place).prepare()
                }
            assertEquals(Step.SignIn, prepared().step) // no role file: the Main PC itself
            roleFile(place).apply { parentFile.mkdirs() }.writeText("device")
            assertEquals(Step.Connect, prepared().step)
            val linked = File(place.home, "device.json")
            assertEquals(TUNNEL_URL, tunnelUrl(linked))
            linked.writeText("""{"url": "wss://clark.example.org/devices"}""")
            prepared().let { assertEquals(Step.SignIn to "wss://clark.example.org/devices", it.step to it.url) }
            assertEquals("wss://clark.example.org/ui", tunnelUrl(linked))
            linked.writeText("""{"url": "wss://clark.example.org/abcdefghij/devices"}""")
            assertEquals("wss://clark.example.org/abcdefghij/ui", tunnelUrl(linked))
            linked.writeText("""{"url": "ws://127.0.0.1:56330/devices"}""") // the Main PC's own
            assertEquals(TUNNEL_URL, tunnelUrl(linked))
        }

    @Test
    fun onlyAWrongCodeMarksTheCells() {
        val s = SetupState(part = Part.App)
        s.problem = "Failed: Sign-in refused: mfa_verification_failed"
        assertTrue(s.wrongCode)
        s.problem = "Failed: Sign-in refused: invalid_credentials"
        assertFalse(s.wrongCode)
        s.problem = "Failed: Cannot reach the database or a service (ConnectError): "
        assertFalse(s.wrongCode)
        s.problem = null
        assertFalse(s.wrongCode)
    }

    @Test
    fun theMainComputerSaysThatItTakesOver() {
        assertTrue("C:\\clark" in mainText("C:\\clark") && "takes over" in mainText("C:\\clark").lowercase())
        assertFalse("over" in mainText(null))
    }
}
