package com.aston4215.clark.notify

import android.app.Notification
import android.content.Context
import android.media.AudioAttributes
import android.media.AudioManager
import android.media.AudioPlaybackConfiguration
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.voice.CallService
import com.aston4215.clark.voice.TalkNow

/** The signs that something rings now; [began] runs at each new one, once [on] already says so. Any thread. */
class Ringing(private val began: () -> Unit) {
    private val signs = HashSet<String>()

    val on: Boolean
        get() = synchronized(signs) { signs.isNotEmpty() }

    fun set(sign: String, on: Boolean) {
        if (
            synchronized(signs) {
                if (on) signs.add(sign)
                else {
                    signs.remove(sign)
                    false
                }
            }
        )
            began() // outside the lock: it takes Control's
    }

    /** Forgets the signs that start with [prefix]. */
    fun drop(prefix: String) = synchronized(signs) { signs.removeAll { it.startsWith(prefix) } }
}

/** A ringtone or an alarm sound, of any app (no permission is needed to hear of it). */
fun ringSound(usage: Int) = usage == AudioAttributes.USAGE_NOTIFICATION_RINGTONE || usage == AudioAttributes.USAGE_ALARM

/** A call or an alarm that wants the whole screen: how one that only vibrates is known. */
fun ringNotice(category: String?, fullScreen: Boolean) =
    fullScreen && (category == Notification.CATEGORY_CALL || category == Notification.CATEGORY_ALARM)

/**
 * A phone call or another app's call goes on. Clark's own talk ([clarks]) uses the same mode, and works beside control.
 */
fun inCall(mode: Int, clarks: Boolean) =
    mode == AudioManager.MODE_IN_CALL || mode == AudioManager.MODE_IN_COMMUNICATION && !clarks

/**
 * The phone's calls and alarms, of every app: a ring ends Clark's control at once (`Control.makeWay`, owner decision
 * 2026-12-26), and Clark takes no phone that rings or is in a call. Three signs, each of which can be missing: the
 * ring's sound, the system's ringing mode (a phone call on vibrate), a full-screen notification (with Notification
 * access).
 */
object Rings {
    private val ringing = Ringing { if (started) LinkService.takeBack?.invoke(false) }
    @Volatile private var started = false

    private val sounds =
        object : AudioManager.AudioPlaybackCallback() {
            override fun onPlaybackConfigChanged(configs: MutableList<AudioPlaybackConfiguration>) = heard(configs)
        }
    private val modes = AudioManager.OnModeChangedListener { ringing.set("mode", it == AudioManager.MODE_RINGTONE) }

    private fun heard(configs: List<AudioPlaybackConfiguration>) =
        ringing.set("sound", configs.any { ringSound(it.audioAttributes.usage) })

    fun start(context: Context) {
        val audio = context.getSystemService(AudioManager::class.java)
        started = true
        audio.registerAudioPlaybackCallback(sounds, null)
        audio.addOnModeChangedListener(context.mainExecutor, modes)
        heard(audio.activePlaybackConfigurations) // one that rings already
        modes.onModeChanged(audio.mode)
    }

    fun stop(context: Context) {
        val audio = context.getSystemService(AudioManager::class.java)
        started = false
        audio.unregisterAudioPlaybackCallback(sounds)
        audio.removeOnModeChangedListener(modes)
        ringing.set("sound", false)
        ringing.set("mode", false)
    }

    /** Another app's notification was posted or updated, or went. */
    fun notice(key: String, n: Notification?) =
        ringing.set("notice $key", n != null && ringNotice(n.category, n.fullScreenIntent != null))

    /** The listener is gone: nothing tells when these end. */
    fun noNotices() = ringing.drop("notice ")

    /**
     * `running`: Clark holds the phone already. Then only a ring counts: the call may be one Clark dialed for the
     * owner.
     */
    fun bars(context: Context, running: Boolean): Boolean =
        ringing.on ||
            clarkRings(context) ||
            !running &&
                inCall(
                    context.getSystemService(AudioManager::class.java).mode,
                    TalkNow.state.value != null || CallService.shown.value != null,
                )
}

/** Clark's own call rings, or a critical alarm is not read yet: its buttons are the owner's. */
fun clarkRings(context: Context) = CallService.shown.value?.answered == false || Notifications.critical(context) != null
