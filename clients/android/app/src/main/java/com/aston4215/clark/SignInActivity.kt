package com.aston4215.clark

import android.Manifest
import android.app.Activity
import android.app.NotificationManager
import android.app.role.RoleManager
import android.content.Intent
import android.content.pm.PackageInstaller
import android.content.pm.PackageManager
import android.health.connect.HealthConnectManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.PowerManager
import android.provider.Settings
import android.view.WindowManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aston4215.clark.control.ControlService
import com.aston4215.clark.control.Secret
import com.aston4215.clark.control.UNLOCK_FAILURES_MAX
import com.aston4215.clark.control.UnlockStore
import com.aston4215.clark.link.Hosted
import com.aston4215.clark.link.HostedError
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.MainPc
import com.aston4215.clark.link.PairLink
import com.aston4215.clark.link.pairLink
import com.aston4215.clark.link.signInTo
import com.aston4215.clark.link.signedIn
import com.aston4215.clark.notify.PhoneNotifications
import com.aston4215.clark.state.usageAccess
import com.aston4215.clark.ui.AccessTokens
import com.aston4215.clark.ui.Btn
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.Clients
import com.aston4215.clark.ui.Input
import com.aston4215.clark.ui.Kind
import com.aston4215.clark.ui.PairForm
import com.aston4215.clark.ui.PatternPad
import com.aston4215.clark.ui.PermsPage
import com.aston4215.clark.ui.PhonePerm
import com.aston4215.clark.ui.PhoneSetup
import com.aston4215.clark.ui.PhoneSignIn
import com.aston4215.clark.ui.Section
import com.aston4215.clark.ui.T
import com.aston4215.clark.ui.UiActivity
import com.aston4215.clark.ui.darkEdgeToEdge
import java.io.IOException
import kotlin.concurrent.thread

/**
 * Sign-in and the permissions (boards PermsPhone; signed out, the first run of board SetupPhone): each permission shows
 * allowed or not and opens its settings screen. Also the phone unlock's secret (D-CP).
 */
class SignInActivity : ComponentActivity() {
    private val resumed = mutableIntStateOf(0)

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        darkEdgeToEdge()
        // The unlock secret field is always on this screen: no screenshot, recording or recents thumbnail of it (D-CP).
        window.addFlags(WindowManager.LayoutParams.FLAG_SECURE)
        val signedIn = signedIn()
        // From outside, by anyone: it only fills in the first step, and never touches a phone that is signed in.
        val link =
            intent.data
                ?.takeIf { !signedIn && it.isHierarchical }
                ?.let { pairLink(it.getQueryParameter("host"), it.getQueryParameter("code")) }
        if (signedIn && intent.data != null)
            Toast.makeText(this, "This phone is already signed in to Clark.", Toast.LENGTH_LONG).show()
        setContent {
            ClarkTheme {
                var setup by rememberSaveable { mutableStateOf(!signedIn) }
                val tick = resumed.intValue
                if (setup)
                    PhoneSetupFlow(this, tick, link, known = signedIn || MainPc.known(this)) {
                        // opened by the camera's link: there is no Clark behind this page
                        if (link != null) startActivity(Intent(this, UiActivity::class.java))
                        finish()
                    }
                else {
                    val grants = remember(tick) { grants(this) }
                    PermsPage(
                        signedIn(),
                        grants.map { it.perm() },
                        onBack = ::finish,
                        onSignIn = { setup = true },
                        onPerm = { openSettings(grants[it].settings()) },
                        onRestricted = if (remember(tick) { restricted() }) ({ openSettings(appInfo()) }) else null,
                    ) {
                        UnlockSection(this@SignInActivity, tick)
                        Form.PermsExtra(this@SignInActivity, tick)
                    }
                }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        // back from a settings screen: a changed grant makes a running link reconnect (a no-op while signed out)
        LinkService.startIfSignedIn(this, LinkService.CAPABILITIES_CHECK)
        resumed.intValue++
    }
}

fun Activity.appInfo() = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS, Uri.parse("package:$packageName"))

/** A phone may lack one of these screens: its app details hold every permission. */
fun Activity.openSettings(intent: Intent) {
    runCatching { startActivity(intent) }.onFailure { startActivity(appInfo()) }
}

/** A permission the app needs: the board's name and reason, allowed now?, the settings screen that changes it. */
class Grant(
    val title: String,
    val why: String,
    val allowed: () -> Boolean,
    val allowedText: String = "Allowed",
    val settings: () -> Intent,
) {
    fun perm() = PhonePerm(title, why, allowed(), allowedText)
}

/**
 * Android holds back the accessibility service and notification access of an app installed from a file, until the owner
 * allows restricted settings. Not for a store or adb install, and no matter once both are allowed.
 */
fun restrictedApplies(source: Int, accessibility: Boolean, notifications: Boolean): Boolean =
    source in listOf(PackageInstaller.PACKAGE_SOURCE_LOCAL_FILE, PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE) &&
        !(accessibility && notifications)

private fun Activity.restricted(): Boolean =
    restrictedApplies(
        packageManager.getInstallSourceInfo(packageName).packageSource,
        ControlService.enabled(this),
        PhoneNotifications.enabled(this),
    )

/** The home fence needs the precise location (HomeFence.kt): an approximate one "all the time" is not enough. */
fun locationWhy(background: Boolean, precise: Boolean): String =
    if (background && !precise) "Turn on \"Use precise location\": home needs it" else "Knowing when you are home"

/**
 * Every permission, the boards' five first. "Allow restricted settings" comes before them all: an app installed from a
 * file cannot turn on its accessibility service or notification access until the app info page's menu "Allow restricted
 * settings" is used; the first run has a step for it and the page a line, where it applies ([restrictedApplies]).
 */
fun grants(a: Activity): List<Grant> {
    val notifications = a.getSystemService(NotificationManager::class.java)
    val power = a.getSystemService(PowerManager::class.java)
    val roles = a.getSystemService(RoleManager::class.java)
    val app = Uri.parse("package:${a.packageName}")
    fun has(permission: String) = a.checkSelfPermission(permission) == PackageManager.PERMISSION_GRANTED
    val background = has(Manifest.permission.ACCESS_BACKGROUND_LOCATION)
    val precise = has(Manifest.permission.ACCESS_FINE_LOCATION)
    return listOf(
        Grant("Notifications", "Reports, approvals and calls", { notifications.areNotificationsEnabled() }) {
            Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, a.packageName)
        },
        // Voice conversations: "Allow only while using the app" is enough, as the default assistant.
        Grant("Microphone", "Talking to Clark and calls", { has(Manifest.permission.RECORD_AUDIO) }) { a.appInfo() },
        Grant("Accessibility", "Lets Clark use this phone when you ask", { ControlService.enabled(a) }) {
            Intent(Settings.ACTION_ACCESSIBILITY_SETTINGS)
        },
        // The file tools on this phone (D-EU): offered only while granted.
        Grant("Files", "Lets Clark read and change files on this phone", { Environment.isExternalStorageManager() }) {
            Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, app)
        },
        // "Allow all the time" is on the app's location permission page, reached from its details.
        Grant("Location", locationWhy(background, precise), { background && precise }, "All the time") { a.appInfo() },
        // Samsung Health must also be allowed to write there: Samsung Health, Settings, Health Connect.
        Grant("Health data", "What Samsung Health shares through Health Connect", { Form.health(a) }) {
            Intent(HealthConnectManager.ACTION_MANAGE_HEALTH_PERMISSIONS)
                .putExtra(Intent.EXTRA_PACKAGE_NAME, a.packageName)
        },
        Grant(
            "Full-screen alerts",
            "Critical reports over the lock screen",
            { notifications.canUseFullScreenIntent() },
        ) {
            Intent(Settings.ACTION_MANAGE_APP_USE_FULL_SCREEN_INTENT, app)
        },
        Grant(
            "Do Not Disturb access",
            "Critical reports through Do Not Disturb",
            { notifications.isNotificationPolicyAccessGranted },
        ) {
            Intent(Settings.ACTION_NOTIFICATION_POLICY_ACCESS_SETTINGS)
        },
        Grant("Notification access", "This phone's notifications for Clark", { PhoneNotifications.enabled(a) }) {
            Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS)
        },
        // Only the owner can choose it: Default apps, Digital assistant app, Clark.
        Grant(
            "Clark as the assistant",
            "Talking to Clark from the assistant gesture",
            { roles.isRoleHeld(RoleManager.ROLE_ASSISTANT) },
        ) {
            Intent(Settings.ACTION_MANAGE_DEFAULT_APPS_SETTINGS)
        },
        // The foreground app while Phone Use's service is off.
        Grant("Usage access", "The app in front while Accessibility is off", { usageAccess(a) }) {
            Intent(Settings.ACTION_USAGE_ACCESS_SETTINGS, app)
        },
        // Whether a carrier call ended Clark's (voice/CallService.kt `carrierCall`).
        Grant("Phone", "Clark calls back when a phone call cut in", { has(Manifest.permission.READ_PHONE_STATE) }) {
            a.appInfo()
        },
        // The device class of a Bluetooth device (state/DeviceState.kt `isWatch`).
        Grant(
            "Nearby devices",
            "Telling a watch from earphones in a call",
            { has(Manifest.permission.BLUETOOTH_CONNECT) },
        ) {
            a.appInfo()
        },
        Grant(
            "Battery unrestricted",
            "Keeps the connection to Clark open",
            { power.isIgnoringBatteryOptimizations(a.packageName) },
        ) {
            Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, app)
        },
    )
}

/**
 * Signs the owner in with the form's email, password and code, for the Main PC at [host]; [done] on success. The form
 * is cleared of secrets.
 */
fun Activity.signInOwner(form: PhoneSignIn, host: String, done: () -> Unit) {
    val (e, p, t) = Triple(form.email.trim(), form.password, form.code.trim())
    form.busy = true
    form.problem = null
    form.wrongCode = false
    thread(name = "clark-signin") {
        val result = runCatching {
            val session = Hosted().signIn(e, p, t)
            signInTo(host, session).also { AccessTokens.latest.value = session }
        }
        runOnUiThread {
            form.busy = false
            form.password = ""
            form.code = ""
            result
                .onSuccess { moved ->
                    LinkService.start(this, LinkService.SIGNED_IN) // a running link takes the new session
                    if (moved) Clients.get(this).reload() // it may be connected to the Main PC before
                    done()
                }
                .onFailure {
                    form.problem = signInProblem(it)
                    form.wrongCode = isWrongCode(it)
                }
        }
    }
}

fun isWrongCode(e: Throwable): Boolean = e is HostedError && e.reason == "mfa_verification_failed"

/** "Add watch" failed at the watch; the message is a sentence for the owner. */
class WatchError(message: String) : Exception(message)

/**
 * A failed sign-in as the form says it: the common GoTrue codes as a sentence, any other with its code or the kind of
 * failure only (never the password or the code).
 */
fun signInProblem(e: Throwable): String =
    when {
        e is IOException -> "Network error. Try again."
        e is WatchError -> e.message!!
        e !is HostedError -> "Sign-in failed: ${e::class.simpleName}"
        e.reason == "invalid_credentials" -> "Wrong email or password."
        isWrongCode(e) -> "Wrong code. Enter the current one from your authenticator."
        e.reason == "no_totp_factor" -> "This account has no authenticator set up."
        e.status == 429 || e.reason.startsWith("over_") -> "Too many tries. Wait a minute and try again."
        else -> "Sign-in failed: ${e.reason}"
    }

/**
 * Board SetupPhone's four steps, the first with "Connect to the Main PC" before the sign-in unless it is [known] here.
 * [link]: a scanned QR code's. [tick] changes on every resume, so the grants are read again.
 */
@Composable
fun PhoneSetupFlow(
    a: Activity,
    tick: Int,
    link: PairLink? = null,
    known: Boolean = MainPc.known(a),
    onDone: () -> Unit,
) {
    var step by rememberSaveable { mutableStateOf(0) }
    var connecting by rememberSaveable { mutableStateOf(link != null || !known) }
    var host by rememberSaveable { mutableStateOf(MainPc.host) }
    val pair = remember { PairForm(link?.host ?: MainPc.host, link?.code.orEmpty(), saved = MainPc.host) }
    val form = remember { PhoneSignIn() }
    val restricted = remember(tick) { a.restricted() }
    val grants = remember(tick) { grants(a) }
    val device = remember { Settings.Global.getString(a.contentResolver, Settings.Global.DEVICE_NAME) ?: Build.MODEL }
    PhoneSetup(
        step,
        form,
        grants.map { it.perm() },
        device,
        host,
        onSignIn = { a.signInOwner(form, host) { step = if (restricted) 1 else 2 } },
        onAppInfo = {
            a.openSettings(a.appInfo())
            step = 2
        },
        onBack = { step = 0 },
        onPerm = { a.openSettings(grants[it].settings()) },
        onContinue = { step = 3 },
        onOpen = onDone,
        onPrev = { step = if (restricted) 1 else 0 },
        pair = pair.takeIf { connecting },
        onPair = {
            if (it != null) host = it
            connecting = it == null
        },
    )
}

/** What the store holds now, as the unlock section says it. */
fun unlockStatus(store: UnlockStore): Int {
    val kind = store.load()?.kind
    return when {
        kind == null -> if (store.stored()) R.string.unlock_unreadable else R.string.unlock_none
        // after the last allowed failure the owner's own unlock no longer ends the pause (control.Unlock): a new save
        // does
        store.paused -> if (store.failures >= UNLOCK_FAILURES_MAX) R.string.unlock_failed else R.string.unlock_paused
        kind == "pin" -> R.string.unlock_ready_pin
        else -> R.string.unlock_ready_pattern
    }
}

/**
 * Stores what was typed or drawn (a pattern as its cell numbers), then tests it: read back from the store and compared.
 */
fun saveUnlock(store: UnlockStore, kind: String, typed: String): Int {
    val s = Secret.of(kind, typed) ?: return if (kind == "pin") R.string.unlock_bad_pin else R.string.unlock_bad_pattern
    store.save(s)
    return if (store.load()?.let { it.kind == s.kind && it.digits == s.digits } == true) R.string.unlock_saved
    else R.string.unlock_unreadable
}

/**
 * The phone unlock's secret (D-CP): set as a PIN (typed) or a pattern (drawn) and tested (read back from the store; the
 * phone is not locked), or removed. What was typed or drawn is cleared once it is stored. Not on a board: a section
 * like the page's others.
 */
@Composable
private fun UnlockSection(a: Activity, tick: Int) {
    var said by remember { mutableStateOf<String?>(null) }
    var pin by remember { mutableStateOf("") }
    var pattern by remember { mutableStateOf("") }
    var sure by remember { mutableStateOf(false) } // Remove asks once more: the stored unlock cannot be brought back
    var changes by remember { mutableIntStateOf(0) } // `said` can be the same words twice: it does not tell a change
    val now = remember(tick, changes) { a.getString(unlockStatus(UnlockStore.of(a))) }
    fun act(failed: Int, action: (UnlockStore) -> Int) {
        val result = runCatching { action(UnlockStore.of(a)) }.getOrElse { failed } // never the value or the message
        said = a.getString(result)
        if (result == R.string.unlock_saved || result == R.string.unlock_removed) {
            pin = ""
            pattern = ""
        }
        sure = false
        changes++
    }
    Section(a.getString(R.string.unlock_title), Modifier.fillMaxWidth()) {
        Text(listOfNotNull(said, now).distinct().joinToString("\n"), style = T.bodySm, color = C.fg3)
        Input(
            pin,
            { pin = it },
            Modifier.fillMaxWidth().padding(top = 10.dp),
            label = a.getString(R.string.unlock_hint),
            secret = true,
        )
        Btn(
            a.getString(R.string.unlock_save_pin),
            { act(R.string.unlock_error) { saveUnlock(it, "pin", pin) } },
            Modifier.padding(top = 10.dp),
        )
        Text(a.getString(R.string.unlock_draw), Modifier.padding(top = 16.dp), style = T.meta, color = C.fg3)
        PatternPad(
            pattern,
            { pattern = it },
            a.getString(R.string.unlock_draw),
            Modifier.align(Alignment.CenterHorizontally),
        )
        Btn(
            a.getString(R.string.unlock_save_pattern),
            { act(R.string.unlock_error) { saveUnlock(it, "pattern", pattern) } },
        )
        Row(Modifier.padding(top = 16.dp)) {
            Btn(
                a.getString(R.string.unlock_remove) + if (sure) "?" else "",
                {
                    if (!sure) sure = true
                    else
                        act(R.string.unlock_remove_error) {
                            it.remove()
                            if (it.stored()) R.string.unlock_remove_error else R.string.unlock_removed
                        }
                },
                kind = if (sure) Kind.Danger else Kind.DangerOutline,
            )
        }
    }
}
