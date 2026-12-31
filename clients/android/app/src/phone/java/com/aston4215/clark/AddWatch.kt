package com.aston4215.clark

import android.app.Activity
import android.content.Context
import android.util.Log
import androidx.activity.ComponentActivity
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.repeatOnLifecycle
import com.aston4215.clark.link.Hosted
import com.aston4215.clark.link.MainPc
import com.aston4215.clark.ui.API_HOST
import com.aston4215.clark.ui.AddWatchSection
import com.aston4215.clark.ui.PhoneSignIn
import com.google.android.gms.tasks.Tasks
import com.google.android.gms.wearable.CapabilityClient
import com.google.android.gms.wearable.Node
import com.google.android.gms.wearable.Wearable
import java.util.concurrent.ExecutionException
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put

private const val NO_WATCH = "No watch with Clark is near this phone."
private const val LOOK_AGAIN_MS = 5_000L

/** The kind of a failure, once: null for none, and for the same kind as the time before. */
internal class FailureLog {
    private var last: String? = null

    @Synchronized
    fun note(e: Throwable?): String? {
        val kind = e?.let { ((it as? ExecutionException)?.cause ?: it)::class.simpleName }
        return kind.takeIf { it != last }.also { last = kind }
    }
}

private val lookups = FailureLog()

/** The reachable watches with Clark; null when they cannot be asked for. Off the main thread. */
private fun Context.clarkWatches(): Set<Node>? {
    val result = runCatching {
        Tasks.await(
                Wearable.getCapabilityClient(this).getCapability("clark_watch", CapabilityClient.FILTER_REACHABLE),
                10,
                TimeUnit.SECONDS,
            )
            .nodes
    } // no Google Play services, a timeout
    lookups.note(result.exceptionOrNull())?.let { Log.w("clark.watch", "the watch was not looked up: $it") }
    return result.getOrNull()
}

/**
 * The watch the page shows after a lookup: the one `shown` while it is there, so the form the owner types in stays,
 * else a near one. A failed lookup (null) says nothing about it.
 */
internal fun nextWatch(shown: Node?, found: Set<Node>?): Node? =
    if (found == null) shown
    else found.firstOrNull { it.id == shown?.id } ?: found.firstOrNull { it.isNearby } ?: found.firstOrNull()

/** What the watch's answer byte says (SessionReceiver.kt); null: signed in and connecting. */
internal fun answerProblem(answer: ByteArray): String? =
    when (answer.singleOrNull()?.toInt()) {
        1 -> null
        2 -> "The watch is signed in. Open Clark on it once to connect."
        else -> "The watch did not take the sign-in. Try again."
    }

/**
 * A new session for the watch `shown` on the page, and for no other. This phone keeps no copy: refresh tokens rotate,
 * so two devices cannot share one.
 */
private fun Activity.addWatch(shown: Node?, form: PhoneSignIn, done: (String) -> Unit) {
    if (form.busy) return // the sixth digit and the button: one sign-in
    val (email, password, code) = Triple(form.email.trim(), form.password, form.code.trim())
    form.busy = true
    form.problem = null
    form.wrongCode = false
    thread(name = "clark-add-watch") {
        val result = runCatching {
            // before the sign-in: a watch that is gone must not use up the code
            val watch = clarkWatches()?.firstOrNull { it.id == shown?.id } ?: throw WatchError(NO_WATCH)
            val session = Hosted().signIn(email, password, code)
            val body = buildJsonObject {
                put("refreshToken", session.refreshToken)
                put("userId", session.userId)
                if (MainPc.host != API_HOST) put("host", MainPc.host)
            }
            val answer = runCatching {
                Tasks.await(
                    Wearable.getMessageClient(this)
                        .sendRequest(watch.id, "/clark/session", body.toString().toByteArray()),
                    30,
                    TimeUnit.SECONDS,
                )
            }
                .getOrElse {
                    Log.w(
                        "clark.watch",
                        "the session was not sent: ${((it as? ExecutionException)?.cause ?: it)::class.simpleName}",
                    )
                    throw WatchError("The watch did not answer. Keep it near this phone and try again.")
                }
            answerProblem(answer)?.let { throw WatchError(it) }
            watch.displayName
        }
        runOnUiThread {
            form.busy = false
            form.password = ""
            form.code = ""
            result.onSuccess(done).onFailure {
                form.problem = signInProblem(it)
                form.wrongCode = isWrongCode(it)
            }
        }
    }
}

/**
 * "Add watch" on the permissions page. While the page is shown the watch is looked for again, so one that comes near
 * appears.
 */
@Composable
fun AddWatch(activity: Activity) {
    val form = remember { PhoneSignIn() }
    var added by remember { mutableStateOf<String?>(null) }
    var watch by remember { mutableStateOf<Node?>(null) }
    LaunchedEffect(activity) {
        (activity as ComponentActivity).lifecycle.repeatOnLifecycle(Lifecycle.State.STARTED) {
            while (true) {
                if (!form.busy && added == null) {
                    val found = withContext(Dispatchers.IO) { activity.clarkWatches() }
                    // a tap during the lookup: the watch it chose stays on the page
                    if (!form.busy) watch = nextWatch(watch, found)
                }
                delay(LOOK_AGAIN_MS)
            }
        }
    }
    AddWatchSection(watch?.displayName, form, added) { activity.addWatch(watch, form) { added = it } }
}
