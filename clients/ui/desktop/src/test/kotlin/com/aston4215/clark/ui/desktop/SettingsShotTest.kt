package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.RestoreDialog
import com.aston4215.clark.ui.SettingsPage
import com.aston4215.clark.ui.SettingsScreen
import com.aston4215.clark.ui.Shell
import com.aston4215.clark.ui.SignInDialog
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.args
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/** Settings beside its boards (W-60a, A-60a): `CLARK_SHOTS=1 gradlew :ui-desktop:test --tests *SettingsShotTest*`. */
class SettingsShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null

    /** The page alone, as the shell holds it: [wide] the Windows page area, else the phone with its menu button. */
    @Composable
    private fun Page(client: UiClient, wide: Boolean, tab: SettingsPage?, over: @Composable () -> Unit = {}) =
        ClarkTheme {
            val shell =
                Shell(client, client.watch("status"), wide, {}, listOf("Sign-in and permissions" to {}), { true })
            val menu: (@Composable () -> Unit)? =
                if (wide) null else ({ IconBtn(I.menu, "Open menu", {}, size = 44.dp, iconSize = 20.dp) })
            CompositionLocalProvider(LocalShell provides shell, LocalMenuButton provides menu) {
                Box(Modifier.fillMaxSize().background(C.bg)) {
                    SettingsScreen(client, tab)
                    over()
                }
            }
        }

    @Test
    fun settings() {
        assumeTrue("CLARK_SHOTS is not set", on)
        shot("settings-win", 1440, 852) { App(it, wide = true, start = Page.Settings) }
        shot("settings-phone", 384, 832) { App(it, wide = false, start = Page.Settings) }
        for (t in SettingsPage.entries) {
            shot("settings-win-${t.name.lowercase()}", 948, 852) { Page(it, true, t) }
            shot("settings-phone-${t.name.lowercase()}", 384, 832) { Page(it, false, t) }
        }
        val unread =
            Fixtures(
                edit = { name, text ->
                    if (name == "catalog") text.replaceFirst("\"state\": \"ok\"", "\"state\": \"not_reached\"")
                    else text
                }
            )
        for (wide in listOf(true, false)) shot(
            "settings-${if (wide) "win" else "phone"}-memory-unread",
            if (wide) 948 else 384,
            if (wide) 852 else 832,
            fixtures = unread,
        ) {
            Page(it, wide, SettingsPage.Memory)
        }
        val until = java.time.Instant.now().plusSeconds(840).toString()
        for ((name, end) in
            listOf("signin" to null, "signin-failed" to "The sign-in failed; nothing was changed")) for (wide in
            listOf(true, false)) shot(
            "settings-${if (wide) "win" else "phone"}-$name",
            if (wide) 948 else 384,
            if (wide) 852 else 832,
        ) {
            Page(it, wide, SettingsPage.Keys) {
                SignInDialog("https://auth.openai.com/codex/device", "K7QF-29XM", until, end) {}
            }
        }
        for (wide in listOf(true, false)) shot(
            "settings-${if (wide) "win" else "phone"}-restore",
            if (wide) 948 else 384,
            if (wide) 852 else 832,
        ) {
            Page(it, wide, SettingsPage.Backup) {
                RestoreDialog(
                    args(
                        "name" to "clark-2026-12-19-0400.dump.enc",
                        "bytes" to 1_400_000_000L,
                        "created_at" to "2026-12-19T04:00:00+09:00",
                        "migration" to "010000",
                    ),
                    "local",
                    {},
                ) {}
            }
        }
    }
}
