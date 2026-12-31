package com.aston4215.clark

import android.content.Context
import com.aston4215.clark.voice.CLARK_RINGS
import com.aston4215.clark.voice.CallService
import com.google.android.gms.wearable.CapabilityClient
import com.google.android.gms.wearable.CapabilityInfo
import com.google.android.gms.wearable.Wearable

/**
 * The watch's Clark app is near and rings by itself. Asked at the link's start, then told of every change (main
 * thread). A phone without the wearable services fails the first task: `rings` stays false, and Telecom rings as
 * without a watch.
 */
object WatchNear : CapabilityClient.OnCapabilityChangedListener {
    @Volatile
    var rings = false
        private set

    private var on = false // main thread

    fun start(context: Context) {
        on = true
        val client = Wearable.getCapabilityClient(context)
        client
            .addListener(this, CLARK_RINGS) // first: no change is missed between the two
            .onSuccessTask { client.getCapability(CLARK_RINGS, CapabilityClient.FILTER_REACHABLE) }
            .addOnSuccessListener(::onCapabilityChanged)
    }

    fun stop(context: Context) {
        Wearable.getCapabilityClient(context).removeListener(this)
        on = false
        rings = false
    }

    override fun onCapabilityChanged(info: CapabilityInfo) {
        if (!on) return // an answer that was on its way when it stopped
        rings = info.nodes.any { it.isNearby }
        if (!rings) CallService.watchGone()
    }
}
