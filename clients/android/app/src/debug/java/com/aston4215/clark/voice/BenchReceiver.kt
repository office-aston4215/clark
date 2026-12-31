package com.aston4215.clark.voice

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import java.io.File

/**
 * The voice latency bench's control (debug builds only; bench/voice_bench.py). Only `adb shell` may send it: the
 * manifest asks for android.permission.DUMP, which no app holds. --ez on true|false the bench owns the microphone's
 * sound (silence and its utterances) or gives it back --es file NAME say bench/NAME (16 kHz mono s16le) from the app's
 * external files folder --el at_ms MS ... starting MS after the last assist gesture (default: at the next frame)
 */
class BenchReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.hasExtra("on")) Bench.on = intent.getBooleanExtra("on", false)
        val name = intent.getStringExtra("file") ?: return
        val pcm = File(context.getExternalFilesDir("bench"), File(name).name).readBytes()
        Bench.say(pcm, if (intent.hasExtra("at_ms")) intent.getLongExtra("at_ms", 0) else null)
    }
}
