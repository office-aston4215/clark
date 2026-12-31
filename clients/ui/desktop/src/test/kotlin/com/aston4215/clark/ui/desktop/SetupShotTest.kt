package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.height
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.AddWatchSection
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.PairForm
import com.aston4215.clark.ui.PermsPage
import com.aston4215.clark.ui.PhonePerm
import com.aston4215.clark.ui.PhoneSetup
import com.aston4215.clark.ui.PhoneSignIn
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/** The phone's setup boards (SetupPhone, PermsPhone). Runs only with CLARK_SHOTS set. */
class SetupShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null

    private val perms =
        listOf(
            PhonePerm("Notifications", "Reports, approvals and calls", true),
            PhonePerm("Microphone", "Talking to Clark and calls", true),
            PhonePerm("Accessibility", "Lets Clark use this phone when you ask", false),
            PhonePerm("Files", "Lets Clark read and change files on this phone", true),
            PhonePerm("Location", "Knowing when you are home", true, "All the time"),
        )

    /**
     * Boards SetupPhone and PermsPhone, 384 x 832; the 36 status bar and the 34 home bar are the system's on a phone.
     */
    private fun phone(name: String, content: @Composable () -> Unit) =
        shot(name, 384, 832) {
            ClarkTheme {
                Column(Modifier.fillMaxSize().background(C.black)) {
                    Spacer(Modifier.height(36.dp))
                    Box(Modifier.weight(1f)) { content() }
                    Spacer(Modifier.height(34.dp))
                }
            }
        }

    @Test
    fun phoneBoards() {
        assumeTrue("CLARK_SHOTS is not set", on)
        val form = PhoneSignIn().apply { email = "me@example.com" }
        for (step in 0..3) phone("phone-setup-$step") {
            PhoneSetup(step, form, perms, "Galaxy S26 Ultra", "clark.aston4215.com", {}, {}, {}, {}, {}, {})
        }
        fun connect(name: String, form: PairForm) =
            phone("phone-connect-$name") {
                PhoneSetup(0, PhoneSignIn(), perms, "", "", {}, {}, {}, {}, {}, {}, pair = form)
            }
        connect("empty", PairForm())
        connect("scanned", PairForm("clark.example.org", "482913"))
        connect("confirm", PairForm("clark.example.org", "482913").apply { ask = "clark.example.org" })
        connect(
            "confirm-long",
            PairForm().apply { ask = "clark.aston4215.com.sign-in.devices.a-rather-long-name.example.org" },
        )
        connect(
            "problem",
            PairForm().apply {
                wrongCode = true
                problem = "The code is wrong or expired. Create a new one on the Main PC."
            },
        )
        phone("phone-perms") { PermsPage(true, perms, {}, {}, {}, {}) }
    }

    /** "Add watch" at the end of the permissions page, in each of its states. */
    @Test
    fun addWatch() {
        assumeTrue("CLARK_SHOTS is not set", on)
        fun form(change: PhoneSignIn.() -> Unit) = PhoneSignIn().apply(change)
        val filled: PhoneSignIn.() -> Unit = {
            email = "me@example.com"
            password = "invented-words"
        }
        fun state(name: String, watch: String?, form: PhoneSignIn, added: String? = null) =
            shot("add-watch-$name", 384, 1060) {
                ClarkTheme { PermsPage(true, perms, {}, {}, {}, null) { AddWatchSection(watch, form, added) {} } }
            }
        state("none", null, form {})
        state("found", "Galaxy Watch8", form {})
        state(
            "ready",
            "Galaxy Watch8",
            form {
                filled()
                code = "123456"
            },
        )
        state(
            "busy",
            "Galaxy Watch8",
            form {
                filled()
                code = "123456"
                busy = true
            },
        )
        state(
            "problem",
            "Galaxy Watch8",
            form {
                filled()
                password = ""
                problem = "The watch did not take the sign-in. Try again."
            },
        )
        state(
            "gone-busy",
            null,
            form {
                filled()
                code = "123456"
                busy = true
            },
        )
        state("gone-problem", null, form { problem = "No watch with Clark is near this phone." })
        state("added", "Galaxy Watch8", form {}, added = "Galaxy Watch8")
    }
}
