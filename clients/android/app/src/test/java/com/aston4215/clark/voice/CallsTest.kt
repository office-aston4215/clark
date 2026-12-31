package com.aston4215.clark.voice

import android.telecom.DisconnectCause
import androidx.core.telecom.CallEndpointCompat
import com.aston4215.clark.Call
import com.aston4215.clark.CallAnswer
import com.aston4215.clark.CallDecline
import com.aston4215.clark.CallHangup
import com.aston4215.clark.Reports
import com.aston4215.clark.notify.pushData
import com.aston4215.clark.notify.pushState
import com.aston4215.clark.wire
import java.io.File
import java.time.Instant
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.currentTime
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

private const val C1 = "00000000-0000-4000-8000-0000000000c1"
private const val C2 = "00000000-0000-4000-8000-0000000000c2"
private val NOW = Instant.parse("2026-12-16T09:00:00Z")

private fun call(id: String = C1, state: String = "ringing", ringUntil: String = "2026-12-16T09:00:30Z") =
    Call(id, state, ringUntil, null)

class CallsTest {
    @Test
    fun ringScreenLine() { // board A-30's third line
        assertNull(ringSub(null))
        assertNull(ringSub(Reports(0, 0, null)))
        assertEquals("2 high reports", ringSub(Reports(5, 2, null)))
        assertEquals("1 new report", ringSub(Reports(1, 0, null)))
    }

    @Test
    fun ringsNewRingingCall() {
        assertEquals(CallStep.Ring(C1, Instant.parse("2026-12-16T09:00:30Z")), callPlan(call(), null, NOW))
        // the database's +00:00 form reads the same
        assertEquals(
            CallStep.Ring(C1, Instant.parse("2026-12-16T09:00:30Z")),
            callPlan(call(ringUntil = "2026-12-16T09:00:30+00:00"), null, NOW),
        )
    }

    @Test
    fun keepsActiveRing() {
        assertEquals(CallStep.Keep, callPlan(call(), C1, NOW))
        assertEquals(CallStep.Keep, callPlan(null, null, NOW))
        assertEquals(CallStep.Keep, callPlan(call(state = "waiting"), null, NOW))
    }

    @Test
    fun stopsWhenStateDropsCall() {
        assertEquals(CallStep.Stop(C1), callPlan(null, C1, NOW))
        assertEquals(CallStep.Stop(C1), callPlan(call(state = "connected"), C1, NOW)) // another device answered
        assertEquals(CallStep.Stop(C1), callPlan(call(state = "waiting"), C1, NOW)) // the ring timed out
        assertEquals(CallStep.Stop(C1), callPlan(call(id = C2), C1, NOW)) // a different call: the old ring goes first
    }

    @Test
    fun ignoresRingPastRingUntil() {
        assertEquals(CallStep.Keep, callPlan(call(ringUntil = "2026-12-16T09:00:00Z"), null, NOW))
        assertEquals(CallStep.Keep, callPlan(call(ringUntil = "2026-12-16T08:59:00Z"), null, NOW))
    }

    @Test
    fun clampsRingToRingSeconds() {
        assertEquals(
            CallStep.Ring(C1, NOW.plusSeconds(RING_SECONDS)),
            callPlan(call(ringUntil = "2026-12-17T09:00:00Z"), null, NOW),
        )
    }

    @Test
    fun pushDoesNotRingCallEndedHere() {
        assertEquals(CallStep.Keep, callPlan(call(), null, NOW, ended = C1))
        assertEquals(CallStep.Ring(C1, Instant.parse("2026-12-16T09:00:30Z")), callPlan(call(), null, NOW, ended = C2))
    }

    @Test
    fun systemEndMapsOnlyOwnerCauses() {
        assertEquals(CallEnd.DECLINE, systemEnd(DisconnectCause.REJECTED, answered = false))
        assertEquals(CallEnd.NONE, systemEnd(DisconnectCause.LOCAL, answered = false))
        assertEquals(CallEnd.NONE, systemEnd(DisconnectCause.BUSY, answered = false))
        assertEquals(CallEnd.HANGUP, systemEnd(DisconnectCause.LOCAL, answered = true))
        assertEquals(
            CallEnd.HANGUP,
            systemEnd(DisconnectCause.UNKNOWN, answered = true),
        ) // a watch, over Bluetooth hands-free
        // the same cause while the owner takes a carrier call: not a hang-up
        assertEquals(CallEnd.DROP, systemEnd(DisconnectCause.UNKNOWN, answered = true, carrier = true))
        assertEquals(CallEnd.HANGUP, systemEnd(DisconnectCause.LOCAL, answered = true, carrier = true))
        assertEquals(CallEnd.NONE, systemEnd(DisconnectCause.UNKNOWN, answered = false))
        assertEquals(CallEnd.DROP, systemEnd(DisconnectCause.OTHER, answered = true))
        assertEquals(CallEnd.DROP, systemEnd(DisconnectCause.ERROR, answered = true))
        assertEquals(CallEnd.DROP, systemEnd(DisconnectCause.REJECTED, answered = true))
    }

    @Test
    fun telecomGetsACallTheWatchRingsForOnlyOnceAnswered() {
        assertEquals(Telecom.INCOMING, telecomStep(answered = false, added = false, telecomRings = true, watch = false))
        assertEquals(Telecom.NONE, telecomStep(answered = false, added = false, telecomRings = false, watch = false))
        assertEquals(Telecom.OUTGOING, telecomStep(answered = true, added = false, telecomRings = false, watch = false))
        assertEquals(Telecom.NONE, telecomStep(answered = true, added = true, telecomRings = true, watch = false))
        assertEquals(Telecom.NONE, telecomStep(answered = true, added = false, telecomRings = false, watch = true))
        // the watch came near while Telecom rang already
        assertEquals(Telecom.NONE, telecomStep(answered = false, added = true, telecomRings = false, watch = false))
    }

    @Test
    fun aWatchThatGoesAwayDuringTheRingGivesTheCallToTelecomOnce() {
        var added = false
        fun step(answered: Boolean, near: Boolean) =
            telecomStep(answered, added, telecomRings = !near, watch = false).also {
                if (it != Telecom.NONE) added = true
            }
        assertEquals(Telecom.NONE, step(answered = false, near = true))
        assertEquals(Telecom.INCOMING, step(answered = false, near = false))
        assertEquals("the ringing one is answered, no second", Telecom.NONE, step(answered = true, near = false))
    }

    /** Hung up here, the message lost with the link: the server rings the call again under the same id. */
    @Test
    fun aCallThatRingsAgainIsTakenUpLikeANewOne() {
        assertEquals(
            CallStep.Keep,
            callPlan(call(), active = null, NOW, ended = C1),
        ) // an old push still does not ring it
        assertTrue(callPlan(call(), active = null, NOW) is CallStep.Ring) // the socket's state does
        val ended = endedAtRing(C1, ended = C1)
        assertEquals(CallStep.Stop(C1), callPlan(call(state = "connected"), active = C1, NOW))
        assertEquals(CallTalk.TAKE_UP, callTalk(C1, held = null, ended = ended))
        // the old hang-up never ends the new ring, nor what follows it
        assertFalse(sendable(CallHangup(C1), held = C1, ended = ended))
        assertFalse(sendable(CallHangup(C1), held = null, ended = ended))
        assertEquals("another call's end stays", C2, endedAtRing(C1, ended = C2))
    }

    @Test
    fun aTalkIsShownByItsCallOrAsAnyOther() {
        val plain = Talking("conv", null, 0, "listening", muted = false, line = null)
        val called = plain.copy(callId = C1)
        assertEquals(plain, outsideCall(plain, held = null))
        assertEquals("a call rings beside it", plain, outsideCall(plain, held = C1))
        assertNull("the call shows it", outsideCall(called, held = C1))
        assertEquals("not held: ended here, or not taken up", called, outsideCall(called, held = null))
        assertEquals(called, outsideCall(called, held = C2))
        assertNull(outsideCall(null, held = null))
    }

    @OptIn(ExperimentalCoroutinesApi::class)
    @Test
    fun theSecondForATalkOutsideItsCallCountsFromWhenItFirstWasOutside() = runTest {
        val called = Talking("conversation", C1, 0, "connecting", false, null)
        val talks = MutableStateFlow<Talking?>(called)
        val seen = mutableListOf<Pair<Long, Talking?>>()
        val job = launch { TalkNow.late(talks).collect { seen += currentTime to it } }
        advanceTimeBy(600)
        talks.value = called.copy(state = "listening")
        advanceTimeBy(600)
        assertEquals(listOf(1_000L to called.copy(state = "listening")), seen)
        talks.value = null // and the next one waits its own second
        advanceTimeBy(100)
        talks.value = called
        advanceTimeBy(1_001)
        assertEquals(listOf(1_200L to null, 2_300L to called), seen.drop(1))
        job.cancel()
    }

    /** Answered on the watch, heard on this phone: its `talk_start` and the state "connected" come in either order. */
    @Test
    fun aCallAnsweredElsewhereIsTakenUpInBothOrders() {
        // talk_start first: the ring held here is answered, and the state then finds nothing ringing
        assertEquals(CallTalk.HELD, callTalk(C1, held = C1, ended = null))
        assertEquals(CallStep.Keep, callPlan(call(state = "connected"), active = null, NOW))
        // "connected" first: it ends the ring here, and the talk brings the call back
        assertEquals(CallStep.Stop(C1), callPlan(call(state = "connected"), active = C1, NOW))
        assertEquals(CallTalk.TAKE_UP, callTalk(C1, held = null, ended = null))
        // both ways it goes to Telecom as an answered call
        assertEquals(Telecom.OUTGOING, telecomStep(answered = true, added = false, telecomRings = true, watch = false))
    }

    @Test
    fun aTalkNeverBringsBackACallEndedHere() {
        assertEquals(CallTalk.PLAIN, callTalk(C1, held = null, ended = C1)) // its hang-up is still on the way
        assertEquals(CallTalk.HELD, callTalk(C1, held = C1, ended = C1)) // it rang again since
        assertEquals(CallTalk.TAKE_UP, callTalk(C2, held = C1, ended = null)) // the next call: the old one goes
    }

    @Test
    fun retriedSendStopsOnceCallIsNotCurrent() {
        assertTrue(sendable(CallAnswer(C1, "2026-12-16T09:00:05Z"), held = C1, ended = null))
        assertFalse(sendable(CallAnswer(C1, "2026-12-16T09:00:05Z"), held = null, ended = C1)) // ended here
        assertFalse(sendable(CallAnswer(C1, "2026-12-16T09:00:05Z"), held = C2, ended = null))
        assertTrue(sendable(CallDecline(C1), held = null, ended = C1)) // its own end
        assertTrue(sendable(CallHangup(C1), held = null, ended = C1))
        assertFalse(sendable(CallHangup(C1), held = C2, ended = C1)) // a newer call rings
        assertFalse(sendable(CallDecline(C1), held = null, ended = C2))
    }

    @Test
    fun routesToEarpieceUnlessHeadset() {
        val ear = CallEndpointCompat.TYPE_EARPIECE
        val speaker = CallEndpointCompat.TYPE_SPEAKER
        val bt = CallEndpointCompat.TYPE_BLUETOOTH
        assertEquals(ear, callRoute(speaker, listOf(ear, speaker), speaker = false))
        assertNull(callRoute(ear, listOf(ear, speaker), speaker = false))
        assertNull(callRoute(bt, listOf(ear, speaker, bt), speaker = false)) // Bluetooth stays
        assertEquals(bt, callRoute(speaker, listOf(ear, speaker, bt), speaker = false)) // Speaker off: back to it
        assertEquals(speaker, callRoute(bt, listOf(ear, speaker, bt), speaker = true))
        assertNull(callRoute(ear, listOf(ear), speaker = true)) // no loudspeaker: stays
    }

    @Test
    fun startsOnTheSpeakerUnlessHeadset() {
        val own = listOf(CallEndpointCompat.TYPE_EARPIECE, CallEndpointCompat.TYPE_SPEAKER)
        assertTrue(speakerFirst(own))
        assertFalse(speakerFirst(own + CallEndpointCompat.TYPE_BLUETOOTH))
        assertFalse(speakerFirst(own + CallEndpointCompat.TYPE_WIRED_HEADSET))
        assertFalse(speakerFirst(emptyList())) // none named yet
    }

    @Test
    fun pushStateReadsCallKeys() {
        val ringing = pushState(pushData("call_id" to C1, "call_state" to "ringing"), NOW)
        assertEquals(C1, ringing.call!!.id)
        assertEquals("ringing", ringing.call.state)
        // a push carries no ring_until (D-BR, ids and states only): the phone rings its own RING_SECONDS
        assertEquals(CallStep.Ring(C1, NOW.plusSeconds(RING_SECONDS)), callPlan(ringing.call, null, NOW))
        assertNull(pushState(pushData(), NOW).call)
    }

    /**
     * contracts/device/call_cases.json: when a call rings, as toast.py `toasts_for` (test_call_cases.py reads it too).
     */
    @Test
    fun callCasesMatchPython() {
        val file =
            File(System.getProperty("clark.samples") ?: error("clark.samples is not set"))
                .resolveSibling("call_cases.json")
        val all = Json.parseToJsonElement(file.readText()).jsonObject
        val now = Instant.parse(all.getValue("now").jsonPrimitive.content)
        val cases = all.getValue("cases").jsonArray
        assertEquals(6, cases.size)
        for (case in cases) {
            val c = case.jsonObject
            val call =
                c.getValue("call").takeIf { it !is JsonNull }?.let { wire.decodeFromJsonElement(Call.serializer(), it) }
            val rings = callPlan(call, null, now) is CallStep.Ring
            assertEquals(c.getValue("name").toString(), c.getValue("rings").jsonPrimitive.boolean, rings)
        }
    }
}
