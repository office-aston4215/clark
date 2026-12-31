package com.aston4215.clark.notify

import android.annotation.SuppressLint
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.VibrationAttributes
import android.os.VibrationEffect
import android.os.VibratorManager

/**
 * The watch's ring and alarm: a phone call's rhythm, until `off`. As an alarm, because Wear OS mutes a ringtone's
 * vibration at times with Do Not Disturb off; so the caller asks about Do Not Disturb itself. The ring and the alarm
 * (`who`) share the one motor: it stops with the last of them. If the process dies, Android stops it.
 */
@SuppressLint("MissingPermission") // only the watch calls it, and its manifest has VIBRATE
object Buzz {
    internal val by = mutableSetOf<String>()

    /** Android stops an app's vibration when a palm or a button turns the screen off; one begun after that goes on. */
    private val dark =
        object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) = again(context)
        }

    @Synchronized
    fun on(context: Context, who: String) {
        if (by.isEmpty())
            context.applicationContext.registerReceiver(
                dark,
                IntentFilter(Intent.ACTION_SCREEN_OFF),
                Context.RECEIVER_NOT_EXPORTED,
            )
        by += who
        vibrate(context)
    }

    @Synchronized
    fun off(context: Context, who: String) {
        if (!last(who)) return
        context.applicationContext.unregisterReceiver(dark)
        vibrator(context).cancel()
    }

    @Synchronized
    private fun again(context: Context) {
        if (by.isNotEmpty()) vibrate(context)
    }

    /** `who` goes; true when nobody is left who asked. */
    internal fun last(who: String) = by.remove(who) && by.isEmpty()

    private fun vibrate(context: Context) =
        vibrator(context)
            .vibrate(
                VibrationEffect.createWaveform(longArrayOf(0, 1000, 1000), 0),
                VibrationAttributes.createForUsage(VibrationAttributes.USAGE_ALARM),
            )

    private fun vibrator(context: Context) = context.getSystemService(VibratorManager::class.java).defaultVibrator
}
