package com.aston4215.clark

import com.aston4215.clark.link.HostedError
import java.io.IOException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SignInProblemTest {
    @Test
    fun commonFailuresReadAsSentencesOthersKeepTheirCode() {
        assertEquals("Wrong email or password.", signInProblem(HostedError("invalid_credentials", 400, true)))
        assertEquals("Network error. Try again.", signInProblem(IOException("reset")))
        assertEquals(
            "Too many tries. Wait a minute and try again.",
            signInProblem(HostedError("over_request_rate_limit", 429, true)),
        )
        assertEquals("Sign-in failed: weak_password", signInProblem(HostedError("weak_password", 422, true)))
        assertEquals("Sign-in failed: IllegalStateException", signInProblem(IllegalStateException("secret text")))
        assertEquals(
            "No watch with Clark is near this phone.",
            signInProblem(WatchError("No watch with Clark is near this phone.")),
        )
    }

    @Test
    fun onlyAWrongCodeMarksTheCells() {
        assertTrue(isWrongCode(HostedError("mfa_verification_failed", 422, true)))
        assertFalse(isWrongCode(IOException("reset")) || isWrongCode(HostedError("invalid_credentials", 400, true)))
    }
}
