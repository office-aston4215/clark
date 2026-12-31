package com.aston4215.clark.voice

import android.os.Bundle
import android.service.voice.VoiceInteractionSession
import android.service.voice.VoiceInteractionSessionService
import android.util.Log
import com.aston4215.clark.Form
import com.aston4215.clark.link.LinkService

/**
 * The session the platform requires of an assistant. The assist gesture (side key, corner swipe) asks `voice` for a
 * conversation on this phone (D-BK amended), through `PhoneVoice.talkKey`, which also opens the microphone at once and
 * keeps its audio until the conversation starts (the pre-listen; Windows mirrors it with the Copilot key held). Nothing
 * is sent while the link is down. It has no screen yet: the session closes as it shows, so no empty window covers the
 * phone.
 */
class ClarkSessionService : VoiceInteractionSessionService() {
    override fun onNewSession(args: Bundle?): VoiceInteractionSession =
        object : VoiceInteractionSession(this) {
            override fun onShow(args: Bundle?, showFlags: Int) {
                Bench.mark("shown")
                if (Form.WATCH)
                    Form.talk(
                        this@ClarkSessionService,
                        null,
                    ) // a talk there has a screen: nobody else would see its microphone
                else
                    LinkService.talkKey?.invoke(null)
                        ?: Log.w("clark.voice", "the side key: the link service is not running, no conversation")
                finish()
            }
        }
}
