package com.aston4215.clark

import android.util.Log
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Session
import com.aston4215.clark.link.signInTo
import com.aston4215.clark.ui.API_HOST
import com.aston4215.clark.ui.mainHost
import com.google.android.gms.tasks.Task
import com.google.android.gms.tasks.Tasks
import com.google.android.gms.wearable.WearableListenerService
import kotlinx.serialization.Serializable

/** The session from "Add watch" on the phone: only Clark's own app, with the same key, can send it (Data Layer). */
class SessionReceiver : WearableListenerService() {
    override fun onRequest(nodeId: String, path: String, request: ByteArray): Task<ByteArray>? {
        if (path != "/clark/session") return null
        val stored =
            handed(request)?.let { (token, user, host) ->
                runCatching { signInTo(host, Session("", token, 0, user)) }
                    .onFailure { Log.w("clark.session", "the watch did not take the session: ${it::class.simpleName}") }
                    .isSuccess
            } ?: false
        var answer =
            0 // the phone reads it (AddWatch.kt `answerProblem`): 0 not stored, 1 stored and linking, 2 stored only
        if (stored) {
            answer =
                runCatching { LinkService.start(this, LinkService.SIGNED_IN) }
                    .onFailure { Log.w("clark.session", "the link did not start: ${it::class.simpleName}") }
                    .fold({ 1 }, { 2 })
        }
        return Tasks.forResult(byteArrayOf(answer.toByte()))
    }
}

@Serializable private class Handed(val refreshToken: String, val userId: String, val host: String = API_HOST)

/** (refresh token, user id, the Main PC's host), or null when it is not a whole session. */
internal fun handed(bytes: ByteArray): Triple<String, String, String>? = runCatching {
    wire
        .decodeFromString(Handed.serializer(), String(bytes))
        .takeIf { it.refreshToken.isNotEmpty() && it.userId.isNotEmpty() }
        ?.let { s -> mainHost(s.host)?.let { Triple(s.refreshToken, s.userId, it) } }
}
    .getOrNull()
