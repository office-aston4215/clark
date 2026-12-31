package com.aston4215.clark.state

import android.net.NetworkCapabilities.TRANSPORT_BLUETOOTH
import android.net.NetworkCapabilities.TRANSPORT_CELLULAR
import android.net.NetworkCapabilities.TRANSPORT_ETHERNET
import android.net.NetworkCapabilities.TRANSPORT_VPN
import android.net.NetworkCapabilities.TRANSPORT_WIFI
import org.junit.Assert.assertEquals
import org.junit.Test

class NetworkTest {
    private fun name(vararg transports: Int) = networkName { it in transports }

    @Test
    fun theTransportHasItsName() {
        assertEquals("ethernet", name(TRANSPORT_ETHERNET))
        assertEquals("wifi", name(TRANSPORT_WIFI, TRANSPORT_VPN))
        assertEquals("cellular", name(TRANSPORT_CELLULAR))
        assertEquals("a watch on its phone's network", "bluetooth", name(TRANSPORT_BLUETOOTH))
        assertEquals("none", name(TRANSPORT_VPN))
    }
}
