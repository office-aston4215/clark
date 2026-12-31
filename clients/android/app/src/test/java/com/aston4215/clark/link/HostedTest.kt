package com.aston4215.clark.link

import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class HostedTest {
    @Test
    fun nonGotrue4xxIsNotDead() {
        assertFalse(HostedError("http_error", 403, false).dead) // a proxy's or captive portal's refusal
        assertTrue(HostedError("refresh_token_not_found", 400, true).dead)
    }

    @Test
    fun clientTimeoutsAreSilence() {
        assertEquals(120_000, http.connectTimeoutMillis)
        assertEquals(120_000, http.readTimeoutMillis)
        assertEquals(120_000, http.writeTimeoutMillis)
        assertEquals(0, http.callTimeoutMillis)
    }

    @Test
    fun gotrueReasonMatchesThePcSide() {
        for (text in
            listOf("<html>", "[]", "\"x\"", "{}", """{"error_code":""}""", """{"error_code":null}""")) assertNull(
            text,
            gotrueReason(text),
        )
        assertEquals("x", gotrueReason("""{"error_code":null,"error":"x"}"""))
        assertEquals("x", gotrueReason("""{"error_code":"","error":"x"}"""))
        assertEquals("x", gotrueReason("""{"error_code":"x"}"""))
        assertEquals("x", gotrueReason("""{"error_code":"x","error":"y"}"""))
    }

    @Test
    fun expiryFromExpiresIn() {
        // expires_in counts from this device's clock; expires_at (the server's clock) only without it
        val both = buildJsonObject {
            put("expires_in", 3600)
            put("expires_at", 5)
        }
        assertEquals(1_003_600L, expiresAt(both, 1_000_000L))
        assertEquals(5L, expiresAt(buildJsonObject { put("expires_at", 5) }, 1_000_000L))
    }
}
