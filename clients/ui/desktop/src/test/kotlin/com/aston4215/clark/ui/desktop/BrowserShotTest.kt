package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.Page
import com.aston4215.clark.ui.WebState
import com.aston4215.clark.ui.WebTab
import com.aston4215.clark.ui.WebTabs
import com.aston4215.clark.ui.WindowChrome
import kotlin.test.Test
import kotlinx.coroutines.flow.MutableStateFlow
import org.junit.Assume.assumeTrue

/**
 * The Browser page beside board W-45 (CLARK_SHOTS); a white box stands for the page, which only a real window draws.
 */
class BrowserShotTest {
    private class Tabs(current: String) : WebTabs {
        override val state =
            MutableStateFlow(
                WebState(
                    listOf(
                        WebTab(
                            "busan",
                            "부산 당일 동선",
                            "file:///D:/reports/busan-day.html",
                            report = true,
                            by = "Clark",
                            back = true,
                        ),
                        WebTab("todo", "오늘 할 일", "file:///D:/reports/today.html", report = true),
                        WebTab(
                            "site",
                            "2단계 인증",
                            "https://login.example.com/",
                            agent = "mail",
                            step = "Approve the sign-in on your phone.",
                            back = true,
                            forward = true,
                        ),
                    ) +
                        if (current == "new") listOf(WebTab("new"))
                        else if (current == "many") (1..14).map { WebTab("t$it", "Tab $it", "https://$it.example/") }
                        else emptyList(),
                    if (current == "many") "t3" else current,
                )
            )

        override fun new() {}

        override fun select(id: String) {}

        override fun close(id: String) {}

        override fun go(id: String, address: String) {}

        override fun back(id: String) {}

        override fun forward(id: String) {}

        override fun reload(id: String) {}

        override fun answered(id: String, never: Boolean) {}

        @Composable
        override fun View(tab: WebTab, shown: Boolean, modifier: Modifier) =
            Box(modifier.background(if (shown) Color.White else Color.Gray))
    }

    private object Frame : WindowChrome {
        @Composable
        override fun DragArea(modifier: Modifier, content: @Composable () -> Unit) = Box(modifier) { content() }

        override fun minimize() {}

        override fun toggleMaximize() {}

        override fun close() {}
    }

    @Test
    fun browserPage() {
        assumeTrue("CLARK_SHOTS is not set", System.getenv("CLARK_SHOTS") != null)
        for (t in listOf("busan", "site", "new", "many")) shot("browser-$t", 1440, 852) {
            App(it, wide = true, start = Page.Browser, chrome = Frame, web = Tabs(t))
        }
        shot("browser-narrow", 1100, 760) {
            App(it, wide = true, start = Page.Browser, chrome = Frame, web = Tabs("site"))
        }
    }
}
