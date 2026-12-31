package com.aston4215.clark.state

import android.annotation.SuppressLint
import android.app.AppOpsManager
import android.app.KeyguardManager
import android.app.usage.UsageEvents
import android.app.usage.UsageStatsManager
import android.bluetooth.BluetoothClass
import android.bluetooth.BluetoothManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.media.AudioDeviceCallback
import android.media.AudioDeviceInfo
import android.media.AudioManager
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.os.BatteryManager
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.Process
import android.view.accessibility.AccessibilityManager
import com.aston4215.clark.Form
import com.aston4215.clark.INPUT_REPORT_SECONDS
import com.aston4215.clark.State
import com.aston4215.clark.control.ControlService
import com.aston4215.clark.control.Unlock
import com.aston4215.clark.control.UnlockStore
import com.aston4215.clark.link.Outbox
import java.time.Instant

/** Output devices worn on or in the ears: wired, USB and Bluetooth headsets and headphones, hearing aids. */
private val EARPHONES =
    setOf(
        AudioDeviceInfo.TYPE_WIRED_HEADSET,
        AudioDeviceInfo.TYPE_WIRED_HEADPHONES,
        AudioDeviceInfo.TYPE_USB_HEADSET,
        AudioDeviceInfo.TYPE_BLUETOOTH_A2DP,
        AudioDeviceInfo.TYPE_BLUETOOTH_SCO,
        AudioDeviceInfo.TYPE_BLE_HEADSET,
        AudioDeviceInfo.TYPE_HEARING_AID,
    )

/** `BluetoothClass.deviceClass` of a device that names no kind. */
internal const val UNCATEGORIZED = 0x1F00

/** By its Bluetooth device class; without one that says (`deviceClass` null or uncategorized), by its name. */
internal fun isWatch(name: CharSequence, deviceClass: Int?): Boolean =
    if (deviceClass == null || deviceClass == UNCATEGORIZED) name.contains("watch", ignoreCase = true)
    else deviceClass == BluetoothClass.Device.WEARABLE_WRIST_WATCH

/**
 * A watch connects as a Bluetooth headset but is a loudspeaker beside its microphone. Its device class can be read only
 * with "Nearby devices" allowed: without it Android hides the address and refuses the class.
 */
@SuppressLint("MissingPermission") // a refusal is caught: the name decides
internal fun AudioDeviceInfo.isWatch(context: Context): Boolean =
    isWatch(
        productName,
        runCatching {
            context
                .getSystemService(BluetoothManager::class.java)
                .adapter
                .getRemoteDevice(address)
                .bluetoothClass
                ?.deviceClass
        }
            .getOrNull(),
    )

/**
 * The Bluetooth headset (its place in [devices], each a type and whether it is a watch) that hears a talk while the
 * phone is in a pocket; null: the phone's own microphone. A headset's microphone also lowers its sound to a call's, so
 * a phone in hand keeps its own.
 */
internal fun headset(screenOn: Boolean, devices: List<Pair<Int, Boolean>>): Int? =
    if (screenOn) null
    else
        devices
            .indexOfFirst { (type, watch) ->
                !watch && type in setOf(AudioDeviceInfo.TYPE_BLUETOOTH_SCO, AudioDeviceInfo.TYPE_BLE_HEADSET)
            }
            .takeIf { it >= 0 }

/**
 * Whether a talk goes to the loudspeaker: the phone offers only its earpiece and its loudspeaker for one (`choices`),
 * and no earphones are among its `outputs` (some play but cannot carry a talk, so they are no choice). Each is a type
 * and whether it is a watch, which counts as neither.
 */
internal fun speakerTalk(choices: List<Pair<Int, Boolean>>, outputs: List<Pair<Int, Boolean>>): Boolean =
    choices.filter { !it.second }.map { it.first }.toSet() ==
        setOf(AudioDeviceInfo.TYPE_BUILTIN_EARPIECE, AudioDeviceInfo.TYPE_BUILTIN_SPEAKER) &&
        outputs.none { (type, watch) -> type in EARPHONES && !watch }

/** How often the foreground app is read from usage stats while the screen is on and Phone Use's service is off. */
const val FOREGROUND_POLL_MS = 5_000L
private const val USAGE_LOOKBACK_MS = 10 * 60_000L

/**
 * The owner's last input: kept at once (`inUse` reads it), reported at most every INPUT_REPORT_SECONDS. Only the
 * owner's: callers leave Clark's own gestures out (`SystemUse.owner`).
 */
class InputClock(private val now: () -> Long, @Volatile var report: (String) -> Unit = {}) {
    @Volatile
    var lastMs: Long? = null
        private set

    private var reportedMs: Long? = null

    @Synchronized
    fun input() {
        val t = now()
        lastMs = t
        if (reportedMs?.let { t - it < INPUT_REPORT_SECONDS * 1000L } == true) return
        reportedMs = t
        report(Instant.ofEpochMilli(t).toString())
    }
}

/** The one clock of the owner's input: DeviceState sends it, ControlService feeds it with touches. */
val lastInput = InputClock(System::currentTimeMillis)

/** The foreground app's package, from Phone Use's window events: DeviceState sends it. */
@Volatile var foregroundReport: (String) -> Unit = {}

/** "Usage access" is on: the foreground app can be read without Phone Use's service (the sign-in screen's row). */
fun usageAccess(context: Context): Boolean =
    context
        .getSystemService(AppOpsManager::class.java)
        .unsafeCheckOpNoThrow(AppOpsManager.OPSTR_GET_USAGE_STATS, Process.myUid(), context.packageName) ==
        AppOpsManager.MODE_ALLOWED

/**
 * What the phone knows of itself (the `state` contract: screen, lock, earphones, Phone Use's service and unlock, app in
 * front, last input, network, battery) into the outbox, while the link service runs. Screen on/off and user-present are
 * the only lock signals an app gets: `locked` is read from KeyguardManager on each of them.
 */
class DeviceState(private val context: Context, private val outbox: Outbox, private val unlock: Unlock) {
    private val power = context.getSystemService(PowerManager::class.java)
    private val keyguard = context.getSystemService(KeyguardManager::class.java)
    private val audio = context.getSystemService(AudioManager::class.java)
    private val connectivity = context.getSystemService(ConnectivityManager::class.java)
    private val usage = context.getSystemService(UsageStatsManager::class.java)
    private val main = Handler(Looper.getMainLooper())
    private var polledTo = 0L // main thread only
    private val accessibility = context.getSystemService(AccessibilityManager::class.java)
    // the owner turned Phone Use's service on or off in Accessibility settings
    private val services = AccessibilityManager.AccessibilityServicesStateChangeListener { controlChanged() }
    private val screen =
        object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                // the owner unlocked it: the pause ends; Clark's entry is no input
                if (intent.action == Intent.ACTION_USER_PRESENT && unlock.userPresent()) lastInput.input()
                screenChanged()
            }
        }
    private val battery =
        object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) = batteryChanged(intent)
        }
    private val network =
        object : ConnectivityManager.NetworkCallback() {
            override fun onCapabilitiesChanged(network: Network, caps: NetworkCapabilities) =
                outbox.update(State(network = networkName(caps::hasTransport)))

            override fun onLost(network: Network) = outbox.update(State(network = "none"))
        }
    private val poll =
        object : Runnable {
            override fun run() {
                pollForeground()
                main.postDelayed(this, FOREGROUND_POLL_MS)
            }
        }
    private val devices =
        object : AudioDeviceCallback() {
            override fun onAudioDevicesAdded(addedDevices: Array<out AudioDeviceInfo>) = earphonesChanged()

            override fun onAudioDevicesRemoved(removedDevices: Array<out AudioDeviceInfo>) = earphonesChanged()
        }

    fun start() {
        val filter =
            IntentFilter().apply {
                addAction(Intent.ACTION_SCREEN_ON)
                addAction(Intent.ACTION_SCREEN_OFF)
                addAction(Intent.ACTION_USER_PRESENT)
            }
        context.registerReceiver(screen, filter) // system broadcasts only: no export flag needed
        audio.registerAudioDeviceCallback(devices, null)
        accessibility.addAccessibilityServicesStateChangeListener(services) // on the main thread
        lastInput.report = { outbox.update(State(lastInputAt = it)) }
        foregroundReport = { outbox.update(State(foregroundApp = it)) }
        batteryChanged(
            context.registerReceiver(battery, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        ) // sticky: the first value
        connectivity.registerDefaultNetworkCallback(network)
        screenChanged()
        earphonesChanged()
        controlChanged()
        UnlockStore.changed = ::unlockChanged
        unlockChanged()
    }

    fun stop() {
        context.unregisterReceiver(screen)
        context.unregisterReceiver(battery)
        connectivity.unregisterNetworkCallback(network)
        main.removeCallbacks(poll)
        lastInput.report = {}
        foregroundReport = {}
        audio.unregisterAudioDeviceCallback(devices)
        accessibility.removeAccessibilityServicesStateChangeListener(services)
        UnlockStore.changed = {}
    }

    private fun screenChanged() {
        outbox.update(State(screenOn = power.isInteractive, locked = keyguard.isKeyguardLocked))
        main.removeCallbacks(poll)
        if (power.isInteractive && !Form.WATCH) main.post(poll) // a watch has no usage access to read
    }

    private fun batteryChanged(intent: Intent?) {
        val level = intent?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = intent?.getIntExtra(BatteryManager.EXTRA_SCALE, -1) ?: -1
        if (level >= 0 && scale > 0) outbox.update(State(battery = level * 100 / scale))
    }

    /** Without Phone Use's service, the last app resumed since the previous poll; null without usage access. */
    private fun pollForeground() {
        val now = System.currentTimeMillis()
        val from = if (polledTo > 0) polledTo else now - USAGE_LOOKBACK_MS
        polledTo = now
        if (ControlService.current != null) return // its window events say it
        if (!usageAccess(context)) return
        val events = usage.queryEvents(from, now)
        val event = UsageEvents.Event()
        var last: String? = null
        while (events.getNextEvent(event)) if (
            event.eventType == UsageEvents.Event.ACTIVITY_RESUMED && event.packageName != context.packageName
        ) {
            last = event.packageName // Clark's own screens are not the owner's app (the service path skips them too)
        }
        last?.let { outbox.update(State(foregroundApp = it)) }
    }

    private fun controlChanged() = outbox.update(State(control = ControlService.enabled(context)))

    private fun unlockChanged() = outbox.update(State(unlock = if (Form.WATCH) "none" else unlock.state()))

    private fun earphonesChanged() =
        outbox.update(
            State(
                earphones =
                    audio.getDevices(AudioManager.GET_DEVICES_OUTPUTS).any {
                        it.type in EARPHONES && !it.isWatch(context)
                    }
            )
        )
}

/** The contract's name for a network's transports. */
internal fun networkName(has: (Int) -> Boolean): String =
    when {
        has(NetworkCapabilities.TRANSPORT_WIFI) -> "wifi"
        has(NetworkCapabilities.TRANSPORT_CELLULAR) -> "cellular"
        has(NetworkCapabilities.TRANSPORT_ETHERNET) -> "ethernet"
        has(NetworkCapabilities.TRANSPORT_BLUETOOTH) -> "bluetooth" // a watch on its phone's network
        else -> "none" // a VPN alone
    }
