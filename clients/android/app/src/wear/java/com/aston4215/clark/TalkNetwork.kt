package com.aston4215.clark

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withTimeoutOrNull

/**
 * A stream over the phone's Bluetooth arrives 1 to 3 s late (measured), so a talk asks for the watch's own Wi-Fi or
 * mobile network and the whole process uses it until `release`. Without one the talk runs over Bluetooth. Only sockets
 * opened from then on use it: a link that is up stays where it is.
 */
class TalkNetwork(context: Context) {
    private val manager = context.getSystemService(ConnectivityManager::class.java)
    private val got = MutableStateFlow<Network?>(null)
    private var callback: ConnectivityManager.NetworkCallback? = null

    @Synchronized
    fun want() {
        if (callback != null) return
        val asked =
            object : ConnectivityManager.NetworkCallback() {
                // One already on its way when `release` ran must not bind the process again: nothing would undo it.
                override fun onAvailable(network: Network) =
                    synchronized(this@TalkNetwork) {
                        if (callback === this && manager.bindProcessToNetwork(network)) got.value = network
                    }

                override fun onLost(network: Network) =
                    synchronized(this@TalkNetwork) {
                        if (callback === this && got.compareAndSet(network, null)) manager.bindProcessToNetwork(null)
                    }
            }
        callback = asked
        try {
            manager.requestNetwork(
                NetworkRequest.Builder()
                    .addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                    .addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                    .addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR)
                    .build(),
                asked,
            )
        } catch (e: RuntimeException) { // refused, or too many requests: the talk runs over Bluetooth
            callback = null
            Log.w(TAG, "no network of its own was asked for: ${e::class.simpleName}")
        }
    }

    /** Waits WAIT_MS at most. */
    suspend fun ready() {
        val from = SystemClock.elapsedRealtime()
        val network = withTimeoutOrNull(WAIT_MS) { got.first { it != null } }
        Log.i(
            TAG,
            "network for the talk: ${if (network == null) "Bluetooth" else "own"} after ${SystemClock.elapsedRealtime() - from} ms",
        )
    }

    @Synchronized
    fun release() {
        val asked = callback ?: return
        callback = null
        runCatching { manager.unregisterNetworkCallback(asked) }
        if (got.value == null) return
        got.value = null
        manager.bindProcessToNetwork(null)
    }

    private companion object {
        const val TAG = "clark.talk"
        const val WAIT_MS = 3_000L
    }
}
