package com.aston4215.clark.control

import android.app.Activity
import android.app.KeyguardManager
import android.os.Bundle
import android.os.Looper
import android.util.Log
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

/**
 * At most this long for UnlockActivity to be destroyed after the unlock; then the session goes on (logged), so its
 * releases and the relock always run.
 */
private const val UNLOCK_CLOSE_MS = 2000L

/**
 * The phone unlock's first step: a translucent `showWhenLocked`, `turnScreenOn` window with nothing in it (manifest)
 * that asks the keyguard to go, which brings up its bouncer for `Unlock`. Finishes on the keyguard's answer, or when
 * the unlock is over (`close`), so it never sits over the owner's touches.
 */
class UnlockActivity : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        current = this
        dismiss(again = true)
    }

    /**
     * On a lit lock screen the first request can be cancelled by this window's own occlusion of the keyguard (seen on
     * the owner's phone): one more request then shows the bouncer.
     */
    private fun dismiss(again: Boolean) {
        getSystemService(KeyguardManager::class.java)
            .requestDismissKeyguard(
                this,
                object : KeyguardManager.KeyguardDismissCallback() {
                    override fun onDismissSucceeded() = finish()

                    override fun onDismissCancelled() = if (again && !isFinishing) dismiss(again = false) else finish()

                    override fun onDismissError() = finish()
                },
            )
    }

    private val destroyed = CountDownLatch(1)

    override fun onDestroy() {
        if (current === this) current = null
        destroyed.countDown()
        super.onDestroy()
    }

    companion object {
        @Volatile private var current: UnlockActivity? = null

        /**
         * Finishes the activity if it is still up and, off the main thread, waits at most UNLOCK_CLOSE_MS until it is
         * destroyed, so its window is not in the session's first read; past that it logs and goes on. The session's end
         * (an interrupt) stops the wait; no read follows then.
         */
        fun close() {
            val a = current ?: return
            a.runOnUiThread(a::finish)
            if (Looper.myLooper() == Looper.getMainLooper()) return
            try {
                if (!a.destroyed.await(UNLOCK_CLOSE_MS, TimeUnit.MILLISECONDS))
                    Log.w("clark.control", "the unlock activity is not gone yet")
            } catch (e: InterruptedException) {
                Thread.currentThread().interrupt()
            }
        }
    }
}
