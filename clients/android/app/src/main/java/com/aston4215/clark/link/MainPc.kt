package com.aston4215.clark.link

import android.content.Context
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.ui.API_HOST
import com.aston4215.clark.ui.AccessTokens
import com.aston4215.clark.ui.mainHost

/** Where this device's Main PC is: the host its owner signed in to, else the one compiled in. */
object MainPc {
    @Volatile
    var host = API_HOST
        private set

    val linkUrl
        get() = "wss://$host/devices"

    val uiUrl
        get() = "wss://$host/ui"

    private fun prefs(context: Context) =
        context.applicationContext.getSharedPreferences("main_pc", Context.MODE_PRIVATE)

    /** A Main PC was signed in to here before; the sign-in then needs no pairing code. */
    fun known(context: Context): Boolean = prefs(context).contains("host")

    /** Once per process, before any connection (`ClarkApp`). */
    fun load(context: Context) {
        prefs(context).getString("host", null)?.let(::mainHost)?.let { host = it }
    }

    /** [host] from [mainHost], kept with the sign-in that was made for it; before the link starts. */
    fun save(context: Context, host: String) {
        prefs(context).edit().putString("host", host).commit()
        this.host = host
    }
}

/**
 * Stores a new [session] for the Main PC at [host]. When that is another one than before (or another account's), what
 * waited for or came from the old one goes first. Returns whether it is.
 */
fun Context.signInTo(host: String, session: Session): Boolean =
    SessionStore(this)
        .signIn(session, { user -> host != MainPc.host || user != null && user != session.userId }) { moved ->
            if (moved) AccessTokens.latest.value = null // the UI waits for the new session's
            MainPc.save(this, host)
            if (moved) Outbox.open(this).leave()
        }
        .also { if (!it) Notifications.forget(this) }

/** What a pairing link says: the host to ask and its code. Written by whoever made the QR code: only a proposal. */
class PairLink(val host: String, val code: String)

/** `clark://pair?host=...&code=...`, null when either part is not what it should be. */
fun pairLink(host: String?, code: String?): PairLink? {
    val main = host?.let(::mainHost) ?: return null
    return code?.takeIf { Regex("[0-9]{6}").matches(it) }?.let { PairLink(main, it) }
}
