package com.aston4215.clark.voice

import android.content.Intent
import android.os.RemoteException
import android.speech.RecognitionService
import android.speech.SpeechRecognizer

/**
 * The recognition service the assistant's XML names, which the platform requires. Clark's own speech recognition runs
 * in the conversation (the cloud providers or local STT), so this one recognizes nothing for other apps, and says so at
 * once: an app that asked would otherwise wait for an answer that never comes.
 */
class ClarkRecognitionService : RecognitionService() {
    override fun onStartListening(recognizerIntent: Intent?, listener: Callback?) {
        try {
            listener?.error(SpeechRecognizer.ERROR_CLIENT)
        } catch (e: RemoteException) {
            // the app that asked is gone
        }
    }

    override fun onStopListening(listener: Callback?) {}

    override fun onCancel(listener: Callback?) {}
}
