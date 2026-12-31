package com.aston4215.clark.ui

import com.aston4215.clark.link.Session
import kotlinx.coroutines.async
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Test

class AccessTokensTest {
    @After
    fun reset() {
        AccessTokens.latest.value = null
    }

    @Test
    fun waitsForAFreshSessionThenGivesItsToken() = runTest {
        AccessTokens.latest.value = Session("old", "r", nowSeconds() + 10, "u") // inside the refresh margin
        val token = async { AndroidTokens("dev").token() }
        runCurrent()
        assertFalse(token.isCompleted)
        AccessTokens.latest.value = Session("new", "r2", nowSeconds() + 3600, "u")
        assertEquals("new", token.await().value)
        assertEquals("dev", token.await().deviceId)
    }
}
