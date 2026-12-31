package com.aston4215.clark

import com.aston4215.clark.ui.API_HOST
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class SessionReceiverTest {
    @Test
    fun onlyAWholeSessionIsTaken() {
        assertEquals(Triple("r", "u", API_HOST), handed("""{"refreshToken":"r","userId":"u"}""".toByteArray()))
        assertEquals(
            Triple("r", "u", "clark.example.org"),
            handed("""{"refreshToken":"r","userId":"u","host":"clark.example.org"}""".toByteArray()),
        )
        assertEquals(
            Triple("r", "u", "clark.example.org/abcdefghij"),
            handed("""{"refreshToken":"r","userId":"u","host":"clark.example.org/abcdefghij"}""".toByteArray()),
        )
        for (bad in
            listOf(
                "",
                "{}",
                """{"refreshToken":"","userId":"u"}""",
                """{"refreshToken":"r","userId":""}""",
                """{"refreshToken":"r"}""",
                "not json",
                """{"refreshToken":"r","userId":"u","host":"http://clark.example.org"}""",
            )) assertNull(handed(bad.toByteArray()))
    }
}
