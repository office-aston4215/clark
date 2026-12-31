package com.aston4215.clark.control

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

private fun raw(
    role: String,
    name: String = "",
    value: String? = null,
    password: Boolean = false,
    rid: String? = null,
    actions: List<String> = emptyList(),
    children: List<Raw> = emptyList(),
) = Raw(role, name, value, password, emptyList(), listOf(0, 0, 10, 10), rid, actions, children)

class NodesTest {
    @Test
    fun nodesFoldAndHidePassword() {
        // window > layout (nothing: folded) > [title, form (click) > [email, password]]
        val tree =
            raw(
                "framelayout",
                children =
                    listOf(
                        raw(
                            "linearlayout",
                            children =
                                listOf(
                                    raw("text", name = "Sign in"),
                                    raw(
                                        "group",
                                        actions = listOf("click"),
                                        children =
                                            listOf(
                                                raw(
                                                    "edit",
                                                    name = "Email",
                                                    value = "me@a.com",
                                                    actions = listOf("set_text"),
                                                ),
                                                raw(
                                                    "edit",
                                                    name = "Password",
                                                    value = "hunter2",
                                                    password = true,
                                                    actions = listOf("set_text"),
                                                ),
                                                raw("view"), // nothing at all: folded away, no children
                                            ),
                                    ),
                                ),
                        )
                    ),
            )
        val (nodes, handles) = toNodes(listOf(tree))
        assertEquals(listOf("text", "group", "edit", "edit"), nodes.map { it.role })
        assertEquals(listOf(0, 1, 2, 3), nodes.map { it.i })
        assertEquals(listOf(null, null, 1, 1), nodes.map { it.parent }) // folded ancestors give their children up
        assertEquals("me@a.com", nodes[2].value)
        assertNull(nodes[3].value)
        assertEquals(listOf("password"), nodes[3].states)
        assertEquals(false, nodes.toString().contains("hunter2"))
        assertEquals(4, handles.size)
    }

    @Test
    fun theHostComesFromTheBrowsersOwnBarNotFromAPage() {
        val bar =
            raw(
                "edit",
                value = "login.a.com/path?x=1",
                rid = "com.android.chrome:id/url_bar",
                actions = listOf("set_text"),
            )
        val fake = raw("edit", value = "a.com", rid = "com.android.chrome:id/url_bar")
        val page = raw("webview", children = listOf(fake))
        assertEquals(
            "login.a.com",
            host(listOf(raw("framelayout", children = listOf(page, bar))), "com.android.chrome"),
        )
        assertNull(
            host(listOf(raw("framelayout", children = listOf(page))), "com.android.chrome")
        ) // only a page's copy
        assertNull(host(listOf(raw("framelayout", children = listOf(bar))), "com.example.notes")) // not a browser
        for ((pkg, id) in
            mapOf(
                "org.mozilla.firefox" to "org.mozilla.firefox:id/mozac_browser_toolbar_url_view",
                "com.microsoft.emmx" to "com.microsoft.emmx:id/url_bar",
                "com.brave.browser" to "com.brave.browser:id/url_bar",
            )) {
            val own = raw("edit", rid = id, value = "login.a.com/x")
            assertEquals(pkg, "login.a.com", host(listOf(raw("framelayout", children = listOf(own))), pkg))
        }
        assertEquals("a.com", hostOf("https://A.com/x"))
        assertNull(hostOf("search words here"))
    }
}
