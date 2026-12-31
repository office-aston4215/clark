package com.aston4215.clark.link

import javax.crypto.spec.SecretKeySpec
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

class SessionStoreTest {
    @get:Rule val dir = TemporaryFolder()

    private fun session(refresh: String) = Session("", refresh, 0, "user")

    @Test
    fun aRefreshThatEndsAfterASignOutStoresNothing() {
        var cleared = 0
        val key = SecretKeySpec(ByteArray(32), "AES")
        val store = SessionStore(dir.root, { key }) { cleared++ }
        store.save(session("out-1"))
        val before = signOuts
        assertTrue("an ordinary refresh", store.saveIf("out-1", session("out-2")))
        assertEquals("a refresh is no sign-out", before, signOuts)
        store.clearIf("out-2")
        assertEquals(before + 1, signOuts)
        assertEquals(1, cleared)
        assertFalse("its answer came after the sign-out", store.saveIf("out-2", session("out-3")))
        assertNull(store.load())
        assertEquals("nothing is stored", emptyList<String>(), dir.root.list()!!.toList())
        store.save(session("in-1")) // a new sign-in
        assertEquals("in-1", store.load()?.refreshToken)
        assertEquals("a new sign-in does not hide it", before + 1, signOuts)
        assertTrue(store.saveIf("in-1", session("in-2")))
        assertEquals("in-2", store.load()?.refreshToken)
    }

    @Test
    fun aSignInToAnotherMainPcLeavesNothingOfTheOldSession() {
        var cleared = 0
        val key = SecretKeySpec(ByteArray(32), "AES")
        val store = SessionStore(dir.root, { key }) { cleared++ }
        assertFalse(store.signIn(session("a-1"), { false }) {})
        assertFalse("the same one again", store.signIn(session("a-2"), { it != "user" }) {})
        assertEquals(0, cleared)
        val moved =
            store.signIn(session("b-1"), { true }) { assertNull("gone before the Main PC changes", store.load()) }
        assertTrue(moved)
        assertEquals(1, cleared)
        assertFalse("a's refresh came late", store.saveIf("a-2", session("a-3")))
        assertEquals("b-1", store.load()?.refreshToken)
    }
}
