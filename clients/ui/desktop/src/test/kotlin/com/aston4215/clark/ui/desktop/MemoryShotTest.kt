package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.AuroraStrip
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.MemoryAt
import com.aston4215.clark.ui.MemoryScreen
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.Shell
import com.aston4215.clark.ui.UiClient
import com.aston4215.clark.ui.rememberAurora
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/** The Memory page beside its boards (W-30a, A-30a); runs only with CLARK_SHOTS set. */
class MemoryShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null

    @Test
    fun memory() {
        assumeTrue("CLARK_SHOTS is not set", on)
        shot("memory-win", 1440, 900, settleMs = 6000) { App(it, wide = true, start = Page.Memory) }
        shot("memory-phone", 390, 844) { App(it, wide = false, start = Page.Memory) }
        val views =
            listOf(
                "picked" to MemoryAt(picked = "e-minsu"),
                "owner" to MemoryAt(picked = "e-you"),
                "small" to MemoryAt(picked = "z60"),
                "open" to MemoryAt(picked = "e-minsu", open = "m2", raised = true),
                "review" to MemoryAt(tab = 1, raised = true),
                "sources" to MemoryAt(tab = 2, raised = true),
                "people" to MemoryAt(kind = "People"),
                "search" to MemoryAt(query = "계약", searching = true),
                "add" to MemoryAt(add = 0),
                "folder" to MemoryAt(add = 2),
            )
        for ((name, v) in views) {
            shot("memory-win-$name", 1000, 852) { Alone(it, v, wide = true) }
            shot("memory-phone-$name", 384, 772) { Alone(it, v, wide = false) }
        }
        for ((name, v) in
            listOf(
                "today" to MemoryAt(),
                "open" to MemoryAt(picked = "e-minsu", open = "m2", raised = true),
            )) for (wide in listOf(true, false)) shot(
            "memory-${if (wide) "win" else "phone"}-old-$name",
            if (wide) 1000 else 384,
            if (wide) 852 else 772,
            fixtures = Fixtures(closeAfter = 1500L to 1006),
        ) {
            Alone(it, v, wide)
        }
        // the default window: the conversation is a bar over the page's corner
        shot("memory-win-1200", 1200, 760) { App(it, wide = true, start = Page.Memory) }
        shot(
            "memory-win-none",
            1000,
            852,
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        if (name == "memory.cloud")
                            """{"memories": 0, "nodes": [], "links": [], "loose": 0, "review": 0, "today": {"count": 0, "last": []}}"""
                        else text
                    }
                ),
        ) {
            Alone(it, MemoryAt(), wide = true)
        }
    }
}

/** One Memory view as the shell shows it: on the aurora at the Memory layer, the phone's menu button when narrow. */
@Composable
internal fun Alone(client: UiClient, at: MemoryAt, wide: Boolean) {
    ClarkTheme {
        val shell = remember { Shell(client, client.watch("status"), wide, {}, emptyList(), { true }) }
        val menu: (@Composable () -> Unit)? =
            if (wide) null else ({ IconBtn(I.menu, "Open menu", {}, size = 44.dp, iconSize = 20.dp, color = C.fg3) })
        CompositionLocalProvider(LocalShell provides shell, LocalMenuButton provides menu) {
            Box(Modifier.fillMaxSize().background(C.bg)) {
                rememberAurora()?.let { AuroraStrip(it, { Page.Memory.ordinal.toFloat() }) }
                MemoryScreen(client, at)
            }
        }
    }
}
