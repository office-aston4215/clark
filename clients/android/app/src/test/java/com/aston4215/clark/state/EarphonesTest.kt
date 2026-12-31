package com.aston4215.clark.state

import android.bluetooth.BluetoothClass.Device
import android.media.AudioDeviceInfo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

class EarphonesTest {
    @Test
    fun theHeadsetHearsOnlyWhileTheScreenIsOff() {
        val sco = AudioDeviceInfo.TYPE_BLUETOOTH_SCO to false // type, whether it is a watch
        val watch = AudioDeviceInfo.TYPE_BLUETOOTH_SCO to true
        val speaker = AudioDeviceInfo.TYPE_BUILTIN_SPEAKER to false
        assertEquals(2, headset(screenOn = false, listOf(speaker, watch, sco)))
        assertEquals(0, headset(screenOn = false, listOf(AudioDeviceInfo.TYPE_BLE_HEADSET to false)))
        assertNull(headset(screenOn = true, listOf(speaker, sco)))
        assertNull(headset(screenOn = false, listOf(speaker, watch)))
    }

    @Test
    fun aTalkIsLoudOnlyWithoutEarphones() {
        val own = listOf(AudioDeviceInfo.TYPE_BUILTIN_EARPIECE to false, AudioDeviceInfo.TYPE_BUILTIN_SPEAKER to false)
        val wired = AudioDeviceInfo.TYPE_WIRED_HEADSET to false
        val watch = AudioDeviceInfo.TYPE_BLUETOOTH_SCO to true
        assertTrue(speakerTalk(own, own))
        assertTrue(speakerTalk(own + watch, own + watch + (AudioDeviceInfo.TYPE_BLUETOOTH_A2DP to true)))
        assertFalse(speakerTalk(own + wired, own + wired))
        assertFalse(speakerTalk(own + watch + wired, own + watch + wired))
        assertFalse(
            speakerTalk(own, own + (AudioDeviceInfo.TYPE_BLUETOOTH_A2DP to false))
        ) // headphones without a microphone
        assertFalse(speakerTalk(own.drop(1), own.drop(1))) // on the watch or a tablet: no choice to make
    }

    @Test
    fun theDeviceClassTellsAWatchWhateverItsName() {
        assertTrue(isWatch("Aston", Device.WEARABLE_WRIST_WATCH))
        assertFalse(isWatch("Watch party buds", Device.AUDIO_VIDEO_WEARABLE_HEADSET))
    }

    @Test
    fun withoutAClassTheNameTells() {
        // no class: "Nearby devices" is not allowed, or not a Bluetooth device
        assertTrue(isWatch("Galaxy Watch8 (B8BE)", null)) // the phone's name for it in a call, 2026-12-23
        assertFalse(isWatch("Galaxy Buds3 Pro", null))
        assertFalse(isWatch("SM-S948N", null)) // wired earphones have the phone's model as their name
        assertTrue(isWatch("Galaxy Watch8 (B8BE)", UNCATEGORIZED))
    }
}
