package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.AgentsScreen
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.ConnectionsScreen
import com.aston4215.clark.ui.DeviceTab
import com.aston4215.clark.ui.DevicesScreen
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.MemoryAt
import com.aston4215.clark.ui.MemoryScreen
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.SettingsPage
import com.aston4215.clark.ui.SettingsScreen
import com.aston4215.clark.ui.Shell
import com.aston4215.clark.ui.UiClient
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/**
 * Every page before its data comes, to set beside the same page with data: `CLARK_SHOTS=1 gradlew :ui-desktop:test
 * --tests *SkeletonShotTest*`.
 */
class SkeletonShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null
    private val sizes = listOf(Triple("win", 1440, 900), Triple("phone", 390, 844))

    @Test
    fun pages() {
        assumeTrue("CLARK_SHOTS is not set", on)
        for ((where, w, h) in sizes) {
            for (p in Page.entries) shot(
                "load-$where-${p.name.lowercase()}",
                w,
                h,
                settleMs = 1800,
                fixtures = Fixtures("/none", answers = false),
            ) {
                App(it, wide = where == "win", start = p)
            }
            // the phone opens on the chat; Windows has it beside Home
            shot("load-$where-chat", w, h, settleMs = 1800, fixtures = Fixtures("/none", answers = false)) {
                App(it, wide = where == "win")
            }
            // the socket closes before any message came
            shot("$where-never-connected", w, h, fixtures = Fixtures("/none", closeAfter = 300L to 1006)) {
                App(it, wide = where == "win")
            }
        }
    }

    @Composable
    private fun Framed(client: UiClient, wide: Boolean, content: @Composable () -> Unit) = ClarkTheme {
        val menu: (@Composable () -> Unit)? =
            if (wide) null else ({ IconBtn(I.menu, "Open menu", {}, size = 44.dp, iconSize = 20.dp) })
        CompositionLocalProvider(
            LocalShell provides Shell(client, client.watch("status"), wide, {}, emptyList(), { true }),
            LocalMenuButton provides menu,
        ) {
            Box(Modifier.fillMaxSize().background(C.bg)) { content() }
        }
    }

    private val details =
        listOf(
            "agent-settings",
            "agent-tasks",
            "agent-usage",
            "agent-approvals",
            "agent-triggers",
            "device",
            "places",
            "connections",
            "focus",
            "review",
            "sources",
        ) + SettingsPage.entries.map { "set-${it.name.lowercase()}" }

    @Composable
    private fun Detail(name: String, c: UiClient) =
        when (name) {
            "agent-settings" -> AgentsScreen(c, "mail", 5)
            "agent-tasks" -> AgentsScreen(c, "mail", 0)
            "agent-usage" -> AgentsScreen(c, "mail", 2)
            "agent-approvals" -> AgentsScreen(c, "mail", 1)
            "agent-triggers" -> AgentsScreen(c, "mail", 3)
            "device" -> DevicesScreen(c, device = "d2")
            "places" -> DevicesScreen(c, tab = DeviceTab.Places)
            "connections" -> ConnectionsScreen(c)
            "focus" -> MemoryScreen(c, MemoryAt(picked = "m"))
            "review" -> MemoryScreen(c, MemoryAt(tab = 1))
            "sources" -> MemoryScreen(c, MemoryAt(tab = 2))
            else -> SettingsScreen(c, SettingsPage.entries.first { "set-${it.name.lowercase()}" == name })
        }

    @Test
    fun details() {
        assumeTrue("CLARK_SHOTS is not set", on)
        for (name in details) for (wide in listOf(true, false)) shot(
            "load-$name-${if (wide) "win" else "phone"}",
            if (wide) 948 else 390,
            if (wide) 852 else 844,
            settleMs = 500,
            fixtures = Fixtures("/none", answers = false),
        ) {
            Framed(it, wide) { Detail(name, it) }
        }
    }
}
