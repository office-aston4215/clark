package com.aston4215.clark.voice

import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.Flow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.channelFlow
import kotlinx.coroutines.flow.collectLatest
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.launch

/**
 * The phone's open conversation as its screens draw it: the talking pill (board A-3B), the in-call screen (A-31) and
 * the ongoing notification (A-35). `since`: wall clock ms of its start; `state`: connecting, listening, muted, speaking
 * (Clark's audio is being played now), paused or moved; `line`: the sentence that played last; `movedTo`: the device it
 * is heard on instead (the talk was asked for here, on the watch), which this one only shows.
 */
data class Talking(
    val conversationId: String,
    val callId: String?,
    val since: Long,
    val state: String,
    val muted: Boolean,
    val line: String?,
    val movedTo: String? = null,
)

/** RMS of [size] bytes of s16le [pcm] from [from], 0 to 1. */
fun level(pcm: ByteArray, from: Int = 0, size: Int = pcm.size): Float {
    if (size < 2) return 0f
    var sum = 0.0
    for (i in from until from + size - 1 step 2) {
        val v = (pcm[i + 1].toInt() shl 8) or (pcm[i].toInt() and 0xFF)
        sum += v.toDouble() * v
    }
    return (kotlin.math.sqrt(sum / (size / 2)) / 32768).toFloat()
}

object TalkNow {
    /** Set by `PhoneVoice` (through the link service); null: no conversation. */
    val state = MutableStateFlow<Talking?>(null)

    /**
     * The talk for the notification and the pill (`outsideCall`). A call's comes up a moment late: the call may just be
     * taken up, or was just hung up and its talk is about to end.
     */
    fun outsideCall(): Flow<Talking?> =
        late(combine(state, CallService.shown) { talk, call -> outsideCall(talk, call?.id) })

    internal fun late(talks: Flow<Talking?>): Flow<Talking?> = channelFlow {
        var up = false
        var wait: Job? = null // runs from when a talk first was outside its call: its changes do not start it anew
        talks.collectLatest {
            if (it == null) {
                wait?.cancel()
                wait = null
            } else if (it.callId != null && !up) {
                (wait ?: this@channelFlow.launch { delay(CALL_MS) }.also { started -> wait = started }).join()
            }
            up = it != null
            send(it)
        }
    }

    private const val CALL_MS = 1_000L

    /** The talk's sound now, 0..1: Clark's voice while he speaks, else the microphone. */
    val level = MutableStateFlow(0f)

    /** `PhoneVoice.mute` while the link service runs. */
    @Volatile var mute: (Boolean) -> Unit = {}

    /** `PhoneVoice.hangUp` while the link service runs: ends this phone's conversation here and now. */
    @Volatile var end: () -> Unit = {}

    fun toggleMute() {
        state.value?.let { mute(!it.muted) }
    }
}
