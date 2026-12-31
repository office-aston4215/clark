package com.aston4215.clark

import android.Manifest
import android.app.Activity
import android.app.NotificationManager
import android.app.role.RoleManager
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.content.pm.PackageManager
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings
import android.util.Log
import android.widget.Toast
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts.RequestMultiplePermissions
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.style.TextAlign
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.repeatOnLifecycle
import androidx.wear.compose.foundation.lazy.TransformingLazyColumn
import androidx.wear.compose.foundation.lazy.rememberTransformingLazyColumnState
import androidx.wear.compose.material3.Button
import androidx.wear.compose.material3.ButtonDefaults
import androidx.wear.compose.material3.ScreenScaffold
import androidx.wear.compose.material3.SurfaceTransformation
import androidx.wear.compose.material3.SwitchButton
import androidx.wear.compose.material3.SwitchButtonDefaults
import androidx.wear.compose.material3.Text
import androidx.wear.compose.material3.lazy.rememberTransformationSpec
import androidx.wear.compose.material3.lazy.transformedHeight
import com.aston4215.clark.control.ControlService
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.SessionStore
import com.aston4215.clark.link.signedIn
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.notify.PhoneNotifications
import com.aston4215.clark.ui.C
import java.time.Instant
import kotlin.concurrent.thread
import kotlinx.coroutines.delay

/** What the watch app keeps for itself. */
object Watch {
    /** Whether Clark may read health data: the owner's switch, on until turned off. */
    const val HEALTH = "health"

    fun prefs(context: Context): SharedPreferences = context.getSharedPreferences("watch", Context.MODE_PRIVATE)
}

/** Something the app still needs: its name, whether it has it, and the tap that leads there. */
private class Need(val name: String, val ok: Boolean, val open: () -> Unit)

/** The grants of `scripts/build_apk.py` `watch_setup`, in its order. */
private fun needs(a: Activity, ask: (Array<String>) -> Unit): List<Need> {
    fun has(name: String) = a.checkSelfPermission(name) == PackageManager.PERMISSION_GRANTED
    fun permission(name: String, vararg all: String) = Need(name, all.all(::has)) { ask(arrayOf(*all)) }
    fun page(name: String, ok: Boolean, action: String, uri: Uri? = null) =
        Need(name, ok) { a.openSettings(Intent(action, uri)) }
    val app = Uri.parse("package:${a.packageName}")
    val notifications = a.getSystemService(NotificationManager::class.java)
    // Samsung's own setting: one it does not let an app read is not called missing.
    val knock = runCatching { Settings.Global.getString(a.contentResolver, "setting_gesture_launch_app") }
    return listOf(
        permission("Microphone", Manifest.permission.RECORD_AUDIO),
        permission("Notifications", Manifest.permission.POST_NOTIFICATIONS),
        permission("Nearby devices", Manifest.permission.BLUETOOTH_CONNECT),
        permission("Physical activity", Manifest.permission.ACTIVITY_RECOGNITION),
        permission("Location", Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION),
        permission("Heart rate", "android.permission.health.READ_HEART_RATE"),
        // Android asks for these two only after the one above them.
        permission("Location all the time", Manifest.permission.ACCESS_BACKGROUND_LOCATION),
        permission("Heart rate all the time", "android.permission.health.READ_HEALTH_DATA_IN_BACKGROUND"),
        page("Appear on top", Settings.canDrawOverlays(a), Settings.ACTION_MANAGE_OVERLAY_PERMISSION, app),
        page(
            "Battery unrestricted",
            a.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(a.packageName),
            Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
            app,
        ),
        page("Notification access", PhoneNotifications.enabled(a), Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS),
        page(
            "Do Not Disturb access",
            notifications.isNotificationPolicyAccessGranted,
            Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS,
        ),
        page(
            "Clark as the assistant",
            a.getSystemService(RoleManager::class.java).isRoleHeld(RoleManager.ROLE_ASSISTANT),
            Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS,
        ),
        // The accessibility service is the Device Use switch.
        page(
            "Knock knock",
            knock.isFailure || knock.getOrNull() == "${a.packageName}/${TalkActivity::class.java.name}",
            Settings.ACTION_SETTINGS,
        ),
    )
}

/** Forgets the session on this watch and stops the link; [done] on the main thread once it is gone. */
private fun Activity.signOut(done: () -> Unit) {
    thread(name = "clark-sign-out") {
        val gone = runCatching {
            SessionStore(this).run { load()?.let { clearIf(it.refreshToken) } }
            !signedIn() // the link may have renewed the token in between: that session is another one
        }
            .onFailure { Log.w("clark.session", "the watch was not signed out: ${it::class.simpleName}") }
            .getOrDefault(false)
        if (gone) stopService(LinkService.intent(this))
        runOnUiThread {
            if (gone) done() else Toast.makeText(this, "Not signed out. Try again.", Toast.LENGTH_LONG).show()
        }
    }
}

@Composable
fun SettingsPage(a: Activity, onSignedOut: () -> Unit) =
    BoxWithConstraints(Modifier.fillMaxSize().background(C.bg)) {
        val d = maxWidth
        val link by LinkService.linkState.collectAsState()
        // Everything here can change without this page: a system page, the server, a tap still under way.
        var tick by remember { mutableIntStateOf(0) }
        // The grants change on a system page or in its dialog only, and reading them all is slow.
        var back by remember { mutableIntStateOf(0) }
        val lifecycle = LocalLifecycleOwner.current.lifecycle
        LaunchedEffect(lifecycle) {
            lifecycle.repeatOnLifecycle(Lifecycle.State.RESUMED) {
                back++
                while (true) {
                    tick++
                    delay(1000)
                }
            }
        }
        val ask =
            rememberLauncherForActivityResult(RequestMultiplePermissions()) { answers ->
                back++
                // Refused for good: Android asks no more, only the app's own page changes it.
                if (answers.any { (name, ok) -> !ok && !a.shouldShowRequestPermissionRationale(name) })
                    a.openSettings(a.appInfo())
            }
        val stopped = remember(tick) { Outbox.open(a).stopQueued() ?: Notifications.stopKnown(a) ?: false }
        val control = remember(tick) { ControlService.enabled(a) }
        val health = remember(tick) { Watch.prefs(a).getBoolean(Watch.HEALTH, true) }
        val missing = remember(back) { needs(a, ask::launch).filter { !it.ok } }
        var sure by remember { mutableStateOf(false) } // Sign out asks once more
        LaunchedEffect(sure) {
            if (sure) {
                delay(5_000)
                sure = false
            }
        }

        val list = rememberTransformingLazyColumnState()
        val shape = rememberTransformationSpec()
        val label = words(d, .062f).copy(textAlign = TextAlign.Start)
        val quiet = words(d, .053f)
        ScreenScaffold(list) {
            TransformingLazyColumn(
                state = list,
                contentPadding = PaddingValues(start = d * .0925f, end = d * .0925f, top = d * .075f, bottom = d * .3f),
                verticalArrangement = Arrangement.spacedBy(d * .023f),
            ) {
                fun switch(name: String, on: Boolean, change: (Boolean) -> Unit) = item {
                    SwitchButton(
                        on,
                        {
                            change(it)
                            tick++
                        },
                        Modifier.fillMaxWidth().transformedHeight(this, shape),
                        colors =
                            SwitchButtonDefaults.switchButtonColors(
                                checkedContainerColor = C.surface3,
                                checkedContentColor = C.fg,
                                checkedThumbColor = C.black,
                                checkedThumbIconColor = C.black,
                                checkedTrackColor = C.fg,
                                checkedTrackBorderColor = C.fg,
                                uncheckedContainerColor = C.surface3,
                                uncheckedContentColor = C.fg,
                                uncheckedThumbColor = C.fg4,
                                uncheckedTrackColor = C.lineSolid,
                                uncheckedTrackBorderColor = C.lineSolid,
                            ),
                        transformation = SurfaceTransformation(shape),
                    ) {
                        Text(name, style = label)
                    }
                }
                fun button(name: String, tap: () -> Unit) = item {
                    Button(
                        tap,
                        Modifier.fillMaxWidth().transformedHeight(this, shape),
                        colors = ButtonDefaults.buttonColors(containerColor = C.surface3, contentColor = C.fg),
                        transformation = SurfaceTransformation(shape),
                    ) {
                        Text(name, style = label)
                    }
                }
                item {
                    Column(Modifier.padding(bottom = d * .02f), horizontalAlignment = Alignment.CenterHorizontally) {
                        Text("Settings", Modifier.semantics { heading() }, C.fg, style = words(d, .062f, 600))
                        val connected = link == R.string.connected
                        Row(
                            verticalAlignment = Alignment.CenterVertically,
                            horizontalArrangement = Arrangement.spacedBy(d * .02f),
                        ) {
                            Box(Modifier.size(d * .04f).clip(CircleShape).background(if (connected) C.ok else C.fg5))
                            Text(if (connected) "Connected" else "Not connected", color = C.fg3, style = quiet)
                        }
                    }
                }
                switch("Emergency stop", stopped) { on
                    -> // as the phone's tile: queued with its own time, and the link takes it
                    Outbox.open(a).send { seq -> EmergencyStop(seq, on, Instant.now().toString()) }
                    LinkService.startIfSignedIn(a)
                }
                switch("Device Use", control) { on ->
                    // Android lets an app turn its own service off, never on.
                    if (on) a.openSettings(Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS))
                    else ControlService.current?.disableSelf()
                }
                switch("Health", health) { on ->
                    Watch.prefs(a).edit().putBoolean(Watch.HEALTH, on).apply()
                    LiveHealth.apply(a)
                    LinkService.startIfSignedIn(a, LinkService.CAPABILITIES_CHECK)
                }
                item {
                    Text(
                        if (missing.isEmpty()) "Setup: all set" else "Setup: still needed",
                        Modifier.padding(top = d * .02f).semantics { heading() },
                        C.fg3,
                        style = quiet,
                    )
                }
                for (need in missing) button(need.name, need.open)
                button(if (sure) "Tap again to sign out" else "Sign out") {
                    if (sure) a.signOut(onSignedOut) else sure = true
                }
            }
        }
    }
