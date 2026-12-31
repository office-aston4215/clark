package com.aston4215.clark

import com.aston4215.clark.voice.CallShown
import com.aston4215.clark.voice.Talking

/**
 * A talk whose microphone is open here with nothing on the watch to show it: neither the talk screen ([screen]) nor its
 * own [call], held by `CallService`. It ends at once.
 */
internal fun unseen(talk: Talking?, call: String?, screen: Boolean): Boolean =
    talk != null && talk.movedTo == null && !screen && (talk.callId == null || talk.callId != call)

/** What a talk asked for during a [call] is about, for Core: only an answered call is a talk that can take it up. */
internal fun besideCall(call: CallShown, about: About?): About? = about.takeIf { call.answered }

/**
 * Why Clark may not use the watch: off the wrist (or not known to be on it), locked, or a call or an alarm [rings],
 * whose buttons are the owner's.
 */
internal fun barred(worn: Boolean?, locked: Boolean, rings: Boolean): String? =
    when {
        worn != true -> "not_worn"
        locked -> "locked"
        rings -> "busy"
        else -> null
    }

/** Nothing is heard while the settings are open; back on the talk, the owner's own Mute is as it was. */
internal class PageMute(private val mute: (Boolean) -> Unit) {
    private var settings = false
    private var conversation: String? = null
    private var byHand = false

    /** At every change of the page or the talk. */
    fun show(settings: Boolean, talk: Talking?) {
        val turned = settings != this.settings
        this.settings = settings
        if (talk == null) return
        if (talk.conversationId != conversation) {
            conversation = talk.conversationId
            byHand = false
        }
        when {
            settings -> if (!talk.muted) mute(true)
            turned -> mute(byHand)
            else -> byHand = talk.muted
        }
    }
}
