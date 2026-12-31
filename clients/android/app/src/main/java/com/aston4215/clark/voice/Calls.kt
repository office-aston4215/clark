package com.aston4215.clark.voice

import android.telecom.DisconnectCause
import androidx.core.telecom.CallEndpointCompat
import com.aston4215.clark.Call
import com.aston4215.clark.CallAnswer
import com.aston4215.clark.CallDecline
import com.aston4215.clark.CallHangup
import com.aston4215.clark.DeviceMessage
import java.time.Instant
import java.time.OffsetDateTime

/** call.ring_seconds: a push carries no ring_until (D-BR), so a ring it starts lasts this long here. */
const val RING_SECONDS = 30L

/** call.connect_seconds: how long an answer waits for the link, and then for its talk, before the call ends here. */
const val CONNECT_SECONDS = 15L

sealed interface CallStep {
    data class Ring(val id: String, val ringUntil: Instant) : CallStep

    data class Stop(val id: String) : CallStep

    data object Keep : CallStep
}

/**
 * What the phone's ring does for the state's call (socket or push). `active`: the call ringing here, not yet answered.
 * A ringing call not past `ringUntil` rings unless it already does, for RING_SECONDS at most (a far `ring_until` never
 * rings longer); a ring the state no longer shows ringing (read, declined, answered elsewhere, timed out, a newer call)
 * stops; anything else keeps. `ended`: a call the owner declined or hung up here, which a push never rings again (an
 * older push may still show it ringing).
 */
fun callPlan(state: Call?, active: String?, now: Instant, ended: String? = null): CallStep {
    val ringing = state?.takeIf { it.state == "ringing" }
    if (active != null && ringing?.id != active) return CallStep.Stop(active)
    if (ringing == null || ringing.id == active || ringing.id == ended) return CallStep.Keep
    val until = OffsetDateTime.parse(ringing.ringUntil).toInstant()
    return if (now < until) CallStep.Ring(ringing.id, minOf(until, now.plusSeconds(RING_SECONDS))) else CallStep.Keep
}

/** The Data Layer capability the watch sets while its Clark app rings by itself; the phone reads it. */
const val CLARK_RINGS = "clark_rings"

enum class Telecom {
    INCOMING,
    OUTGOING,
    NONE,
}

/**
 * How the call goes to Telecom now. While the watch's Clark app rings by itself, a ringing Telecom call would ring the
 * watch a second time over Bluetooth, so the call is added once it is answered here, as an outgoing one: that rings
 * nowhere. The watch has no Telecom call at all.
 */
fun telecomStep(answered: Boolean, added: Boolean, telecomRings: Boolean, watch: Boolean): Telecom =
    when {
        watch || added -> Telecom.NONE
        answered -> Telecom.OUTGOING
        telecomRings -> Telecom.INCOMING
        else -> Telecom.NONE
    }

enum class CallTalk {
    HELD,
    TAKE_UP,
    PLAIN,
}

/**
 * What the talk of `callId`, just opened, is to the call service. Answered on the watch and heard here, its
 * `talk_start` may come after the state that ended the ring here ("connected"): the call is then taken up again. Not
 * one the owner ended here (`ended`), whose message may still be on its way (`sendable` drops it while a call is held).
 */
fun callTalk(callId: String, held: String?, ended: String?): CallTalk =
    when (callId) {
        held -> CallTalk.HELD
        ended -> CallTalk.PLAIN
        else -> CallTalk.TAKE_UP
    }

/** What `ended` is once `callId` rings: a dropped call rings again under its id, and is then no ended one. */
fun endedAtRing(callId: String, ended: String?): String? = ended.takeIf { it != callId }

/** The talk the ordinary notification and the pill show: any but the one whose call, `held`, has its own. */
fun outsideCall(talk: Talking?, held: String?): Talking? = talk?.takeIf { it.callId == null || it.callId != held }

/** What a call ended by the system tells the server. */
enum class CallEnd {
    DECLINE,
    HANGUP,
    DROP,
    NONE,
}

/**
 * Telecom's `onDisconnect` cause, mapped so that only the owner's causes send the owner's messages: REJECTED while
 * ringing is a decline, LOCAL or UNKNOWN once answered a hang-up. Telecom names no cause when it asks the app to end a
 * call, so a hang-up on a watch, a headset or a car arrives as UNKNOWN; so does a carrier call the owner takes during
 * Clark's (Android 17), which `carrier` (a carrier call rings or runs now) tells apart. That one and anything else (an
 * error, busy) is no owner's: an answered call drops (its talk ends as a failed one, so the server rings again), a
 * ringing one sends nothing (the ring times out on the server). No hold: pausing a talk needs a protocol message.
 */
fun systemEnd(cause: Int, answered: Boolean, carrier: Boolean = false): CallEnd =
    when {
        !answered -> if (cause == DisconnectCause.REJECTED) CallEnd.DECLINE else CallEnd.NONE
        cause == DisconnectCause.LOCAL || (cause == DisconnectCause.UNKNOWN && !carrier) -> CallEnd.HANGUP
        else -> CallEnd.DROP
    }

/**
 * Whether a retried call message may still go: an answer only while its call is the one held here; a decline or a
 * hang-up while its call is the last ended here and no newer call is held.
 */
fun sendable(message: DeviceMessage, held: String?, ended: String?): Boolean =
    when (message) {
        is CallAnswer -> message.callId == held
        is CallDecline -> held == null && message.callId == ended
        is CallHangup -> held == null && message.callId == ended
        else -> true
    }

private val HEADSETS = listOf(CallEndpointCompat.TYPE_BLUETOOTH, CallEndpointCompat.TYPE_WIRED_HEADSET)

/**
 * Whether a call starts on the loudspeaker: endpoints are offered (a watch left out), and none is earphones or
 * Bluetooth.
 */
fun speakerFirst(available: List<Int>): Boolean = available.isNotEmpty() && available.none { it in HEADSETS }

/**
 * The endpoint type a call's audio should take: with `speaker` the loudspeaker; else earphones or Bluetooth when one is
 * current or available, else the earpiece. Null: stay where it is (the wanted one is current, or none is available).
 */
fun callRoute(current: Int?, available: List<Int>, speaker: Boolean): Int? {
    if (!speaker && current in HEADSETS) return null
    val wanted =
        if (speaker) CallEndpointCompat.TYPE_SPEAKER
        else (HEADSETS + CallEndpointCompat.TYPE_EARPIECE).firstOrNull { it in available }
    return wanted?.takeIf { it != current && it in available }
}
