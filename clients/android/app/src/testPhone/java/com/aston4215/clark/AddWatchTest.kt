package com.aston4215.clark

import com.google.android.gms.wearable.Node
import java.io.IOException
import java.util.concurrent.ExecutionException
import java.util.concurrent.TimeoutException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class AddWatchTest {
    @Test
    fun theWatchsAnswerBecomesASentence() {
        val refused = "The watch did not take the sign-in. Try again."
        assertNull(answerProblem(byteArrayOf(1)))
        assertEquals("The watch is signed in. Open Clark on it once to connect.", answerProblem(byteArrayOf(2)))
        for (answer in
            listOf(byteArrayOf(0), byteArrayOf(), byteArrayOf(3), byteArrayOf(-1), byteArrayOf(1, 1))) assertEquals(
            refused,
            answerProblem(answer),
        )
    }

    private class Watch(private val id: String, private val near: Boolean) : Node {
        override fun getId() = id

        override fun getDisplayName() = id

        override fun isNearby() = near
    }

    @Test
    fun theWatchOnThePageStaysWhileItIsThere() {
        val far = Watch("far", false)
        val near = Watch("near", true)
        assertEquals("near", nextWatch(null, setOf(far, near))?.id)
        assertEquals("far", nextWatch(null, setOf(far))?.id)
        assertEquals("the owner types for this one", "far", nextWatch(far, setOf(near, Watch("far", false)))?.id)
        assertEquals("a failed lookup says nothing", "far", nextWatch(far, null)?.id)
        assertNull(nextWatch(null, null))
        assertNull("it is gone", nextWatch(far, emptySet()))
    }

    @Test
    fun aRepeatedFailureIsLoggedOnce() {
        val log = FailureLog()
        assertNull(log.note(null))
        assertEquals("TimeoutException", log.note(TimeoutException("x")))
        assertNull(log.note(TimeoutException("y")))
        assertEquals("IOException", log.note(ExecutionException(IOException("z")))) // the cause says what failed
        assertNull(log.note(null))
        assertEquals("IOException", log.note(IOException())) // it worked in between: a new failure
    }
}
