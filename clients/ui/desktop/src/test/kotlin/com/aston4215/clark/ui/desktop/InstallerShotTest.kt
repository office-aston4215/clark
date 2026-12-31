package com.aston4215.clark.ui.desktop

import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.PairForm
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/**
 * Boards ReinstallWin (W-71) and UninstallWin (W-72) at their size, 640 x 480, with the boards' figures. CLARK_SHOTS
 * only.
 */
class InstallerShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null

    private fun board(name: String, s: InstallerState) = shot(name, 640, 480) { ClarkTheme { InstallerView(s) } }

    private fun update(installed: String = "0.9.2") =
        InstallerState(Flow.Update, "0.10.0", installed).apply {
            migrations = 3
            role = "main"
            logFile = Place().log
        }

    private fun InstallerState.rows(
        vararg rows: Pair<String, Long?>,
        running: String? = null,
        failed: Boolean = false,
    ) {
        rows.forEach { (label, ms) -> works += Work(label).also { it.ms = ms } }
        works.firstOrNull { it.ms == null }?.let { if (failed) it.failed = true else it.progress = running }
        busy = !failed
    }

    /** The installer's Install step part way: three rows done, the voice models at 62%. */
    private fun SetupState.installing() {
        works += Work("Python environment").apply { ms = 42_000 }
        works += Work("Installing WSL and the distro", fromJson = true).apply { ms = 70_000 }
        works += Work("Applying migrations", fromJson = true).apply { ms = 18_000 }
        works += Work("Downloading the voice models", fromJson = true).apply { progress = "62%" }
        stepOf = 10 to 11
        last = """{"log": "Assigning compute devices to local models..."}"""
        busy = true
    }

    private val gb21 = (2.1 * (1L shl 30)).toLong()

    private fun uninstall() =
        InstallerState(Flow.Uninstall, "0.10.0", "0.10.0").apply {
            facts = Facts("%LOCALAPPDATA%\\Clark\\data", gb21, 14, distro = true, backups = true, backupKey = true)
        }

    @Test
    fun boards() {
        assumeTrue("CLARK_SHOTS is not set", on)
        board("reinstall-0-update", update())
        board("reinstall-0-repair", update(installed = "0.10.0"))
        board("reinstall-0-older", update(installed = "0.11.0"))
        board("reinstall-1-older-confirm", update(installed = "0.11.0").apply { screen = Screen.Confirm })
        board(
            "reinstall-setup-takeover",
            InstallerState(Flow.Install, "0.10.0").apply {
                screen = Screen.Setup
                setup =
                    SetupState(part = Part.Installer).also {
                        it.checkout = "C:\\project\\clark"
                        it.checked = true
                    }
            },
        )
        board(
            "reinstall-1-updating",
            update().apply {
                screen = Screen.Working
                rows(
                    "Pause Clark: task disabled, 9 processes stopped" to 4_000L,
                    "Replace program files" to 11_000L,
                    "Sync the environment" to null,
                    "Apply 3 migrations" to null,
                    "Resume Clark" to null,
                    running = "38%",
                )
            },
        )
        board(
            "reinstall-2-done",
            update().apply {
                screen = Screen.Done
                elapsed = 102_000
                back = 9
                answers = true
            },
        )
        board(
            "reinstall-install",
            InstallerState(Flow.Install, "0.10.0").apply {
                rows("Copy program files" to null, "Add Clark to Start and Installed apps" to null, running = "64%")
            },
        )
        board(
            "reinstall-install-done",
            InstallerState(Flow.Install, "0.10.0").apply {
                screen = Screen.Done
                elapsed = 21_000
            },
        )
        fun signIn(f: SetupState.() -> Unit) =
            SetupState(part = Part.App).apply {
                email = "me@example.com"
                password = "secret-pass"
                f()
            }
        shot("signin-1-empty", 420, 680) { ClarkTheme { SignInView(SetupState(part = Part.App)) } }
        shot("signin-2-code", 420, 680) { ClarkTheme { SignInView(signIn { totp = "482" }) } }
        shot("signin-4-busy", 420, 680) {
            ClarkTheme {
                SignInView(
                    signIn {
                        totp = "170254"
                        busy = true
                    }
                )
            }
        }
        shot("signin-5-badcode", 420, 680) {
            ClarkTheme { SignInView(signIn { problem = "Failed: Sign-in refused: mfa_verification_failed" }) }
        }
        fun address(name: String, f: SetupState.() -> Unit) =
            shot("address-$name", 420, 680) {
                ClarkTheme { AddressView(SetupState(part = Part.App).apply { step = Step.Address }.apply(f)) }
            }
        address("busy") { busy = true }
        address("other") {
            failed = true
            problem = "Failed: main_pc_exists: this account already has a Main PC."
        }
        address("failed") {
            failed = true
            problem = "Failed: Cannot reach the address service (ConnectError). Check the network connection."
        }
        address("done") {
            step = Step.Done
            host = "clark.aston4215.com/fvyrmqvxe2"
        }
        fun connect(name: String, form: PairForm.() -> Unit) =
            shot("connect-$name", 420, 680) {
                ClarkTheme { ConnectView(SetupState(part = Part.App).apply { pair.form() }) }
            }
        connect("empty") {}
        connect("code") { code = "482" }
        connect("busy") {
            code = "482913"
            busy = true
        }
        connect("confirm") { ask = "clark.example.org" }
        connect("wrong") {
            wrongCode = true
            problem = "The code is wrong or expired. Create a new one on the Main PC."
        }
        shot("signin-6-device", 420, 680) {
            ClarkTheme {
                SignInView(
                    signIn {
                        choice = "device"
                        totp = "4829"
                    }
                )
            }
        }
        for (step in listOf(Step.Role, Step.Database, Step.Secrets, Step.Install)) {
            board(
                "reinstall-setup-${step.name.lowercase()}",
                InstallerState(Flow.Install, "0.10.0").apply {
                    screen = Screen.Setup
                    setup =
                        SetupState(part = Part.Installer).also {
                            it.step = step
                            it.checked = true
                            it.dataDir = "C:\\Users\\me\\AppData\\Local\\Clark\\data"
                            if (step == Step.Install) it.installing()
                        }
                },
            )
        }
        board(
            "reinstall-fail",
            update().apply {
                screen = Screen.Failed
                rows(
                    "Pause Clark: task disabled, 9 processes stopped" to 4_000L,
                    "Replace program files" to 11_000L,
                    "Sync the environment" to 38_000L,
                    "Apply 3 migrations" to null,
                    "Resume Clark" to null,
                    failed = true,
                )
                last = """{"error": "Step failed with exit code 1: Applying migrations."}"""
            },
        )
        board(
            "reinstall-fail-pausing",
            update().apply {
                screen = Screen.Failed
                rows(
                    "Pause Clark" to null,
                    "Replace program files" to null,
                    "Sync the environment" to null,
                    "Apply 3 migrations" to null,
                    "Resume Clark" to null,
                    failed = true,
                )
                last = "Pausing Clark failed: Clark processes are still running after 30 s"
            },
        )
        states()
        board("uninstall-0-choose", uninstall())
        board(
            "uninstall-0-unread",
            uninstall().apply {
                facts = null
                unread = "Reading the keys failed (exit code 1): cmdkey.exe : Access is denied. ".repeat(3).trim()
            },
        )
        board(
            "uninstall-1-confirm",
            uninstall().apply {
                everything = true
                screen = Screen.Confirm
            },
        )
        board(
            "uninstall-working",
            uninstall().apply {
                everything = true
                screen = Screen.Working
                rows(
                    "Stop Clark: 1 task removed, 9 processes stopped" to 3_000L,
                    "Delete 14 keys in Credential Manager" to 1_000L,
                    "Remove the clark-db WSL distro" to null,
                    "Delete the data folder" to null,
                    "Remove the shortcut and the Installed apps entry" to null,
                    "Remove program files" to null,
                )
            },
        )
        board("uninstall-2-closing", uninstall().apply { screen = Screen.Done })
        board(
            "uninstall-2-done",
            uninstall().apply {
                screen = Screen.Done
                gone = true
            },
        )
        board(
            "uninstall-2-done-everything",
            uninstall().apply {
                everything = true
                screen = Screen.Done
                gone = true
            },
        )
    }

    /** The tall and the long states: nothing may leave the window or push a button from its place. */
    private fun states() {
        fun setup(name: String, step: Step, edit: SetupState.() -> Unit) =
            board(
                "reinstall-setup-$name",
                InstallerState(Flow.Install, "0.10.0").apply {
                    screen = Screen.Setup
                    setup =
                        SetupState(part = Part.Installer).also {
                            it.step = step
                            it.checked = true
                            it.dataDir = "C:\\Users\\me\\AppData\\Local\\Clark\\data"
                            it.edit()
                        }
                },
            )
        val deep = "D:\\Projects\\" + "a-folder-with-a-long-name\\".repeat(5) + "clark"
        setup("device", Step.Role) { choice = "device" }
        setup("long-path", Step.Role) { checkout = deep }
        setup("database-long", Step.Database) {
            authUrl = "https://a.supabase.co"
            dataDir = "$deep\\data"
        }
        setup("database-hosted", Step.Database) {
            authUrl = "https://a.supabase.co"
            hosted = true
            apiUrl = "https://a.supabase.co"
        }
        setup("secrets-stored", Step.Secrets) {
            stored = setOf("google.oauth_client")
            clientId = "1234567890-abcdef.apps.googleusercontent.com"
        }
        val labels = List(9) { "Setup step number ${it + 1}" }
        setup("install-long", Step.Install) {
            labels.forEach { works += Work(it, fromJson = true).apply { ms = 5_000 } }
            installing()
        }
        setup("install-device", Step.Install) {
            choice = "device"
            works += Work("Python environment").apply { ms = 42_000 }
            works += Work("Voice activity model")
            busy = true
        }
        setup("fail", Step.Install) {
            labels.forEach { works += Work(it, fromJson = true).apply { ms = 5_000 } }
            works += Work("Installing WSL and the distro", fromJson = true).apply { this.failed = true }
            last =
                "Failed: Step failed with exit code 1: wsl --install. If WSL was just installed, restart Windows and " +
                    "run setup again; if --name is not recognized, run `wsl --update` first.\n" +
                    "The requested operation is successful. Changes will not be effective until the system is rebooted."
            failed = true
        }
        board(
            "reinstall-fail-long",
            update().apply {
                screen = Screen.Failed
                rows(
                    "Pause Clark: task disabled, 9 processes stopped" to 4_000L,
                    "Replace program files" to null,
                    "Sync the environment" to null,
                    "Apply 3 migrations" to null,
                    "Resume Clark" to null,
                    failed = true,
                )
                last =
                    "Copying failed: $deep\\Clark.exe is in use by another process.\n".repeat(4) +
                        "Clark 0.9.2 is back."
                restored = true
            },
        )
    }
}
