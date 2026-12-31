package com.aston4215.clark.ui

import android.animation.ValueAnimator
import android.content.Context
import android.content.Intent
import android.hardware.biometrics.BiometricManager.Authenticators
import android.hardware.biometrics.BiometricPrompt
import android.os.Bundle
import android.os.CancellationSignal
import android.view.MotionEvent
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.text.TextRange
import androidx.compose.ui.text.input.TextFieldValue
import androidx.lifecycle.lifecycleScope
import com.aston4215.clark.PhoneSetupFlow
import com.aston4215.clark.SignInActivity
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.MainPc
import com.aston4215.clark.link.SessionStore
import com.aston4215.clark.link.signedIn as hasSession
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.state.PhoneLocation
import com.aston4215.clark.voice.TalkNow
import kotlin.coroutines.resume
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharingStarted
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.flow.stateIn
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.withContext

/**
 * Edge to edge with light bar icons on the black app, called before `setContent`. minSdk 34 does not get it by default,
 * and the screens apply the insets themselves (the shell's safeDrawing, keyboard included; prototype MainActivity).
 */
fun ComponentActivity.darkEdgeToEdge() {
    val bars = SystemBarStyle.dark(android.graphics.Color.TRANSPARENT)
    enableEdgeToEdge(bars, bars)
    // A touch through another app's window drawn over this one is dropped (tapjacking).
    window.decorView.filterTouchesWhenObscured = true
}

/** One client for the process: it outlives the activity (rotation, back and forth). */
object Clients {
    private var client: UiClient? = null
    private var stop: StopSwitch? = null

    @Synchronized
    fun stop(context: Context): StopSwitch = stop ?: StopSwitch(get(context), PrefsStore(context)).also { stop = it }

    @Synchronized
    fun get(context: Context): UiClient =
        client
            ?: UiClient(
                    OkHttpConnector({ MainPc.uiUrl }, { MainPc.host }),
                    AndroidTokens(LinkService.deviceId(context.applicationContext)),
                    CoroutineScope(SupervisorJob() + Dispatchers.Default),
                )
                .also {
                    it.start()
                    ChatState.of(it, PrefsStore(context))
                    client = it
                }
}

/**
 * What the app keeps between runs, in its private storage. Written before the call returns: the process may end next.
 */
class PrefsStore(context: Context) : Store {
    private val prefs = context.applicationContext.getSharedPreferences("ui", Context.MODE_PRIVATE)

    override fun read(key: String): String? = prefs.getString(key, null)

    override fun write(key: String, value: String?) {
        prefs.edit().putString(key, value).commit()
    }
}

/**
 * The launcher: the conversation first, pages in the drawer. Signed out (the first run), it shows board SetupPhone:
 * sign-in, restricted settings, the permissions, then the conversation.
 */
class UiActivity : ComponentActivity() {
    private val signedIn = mutableStateOf(false)
    /** The first run is on screen: kept until its last step, though the sign-in lands in its first. */
    private val firstRun = mutableStateOf(false)
    private val resumed = mutableIntStateOf(0)
    /** In front and touched since it came there: the conversation marks reports read only then. */
    private val onScreen = MutableStateFlow(false)
    private var isResumed = false
    /** The talk this phone holds, for the chat's waveform and live line. */
    private val hereTalk by lazy {
        TalkNow.state
            .map { t -> t?.let { HereTalk(it.muted, it.line, TalkNow.level, mute = null) } }
            .stateIn(lifecycleScope, SharingStarted.Eagerly, null)
    }

    /** A notification opened the app: at the conversation, not at the page left open. */
    private fun place(intent: Intent) {
        if (intent.getBooleanExtra(CHAT, false)) ChatState.of(Clients.get(this)).goTo = "chat"
    }

    /** For the map a place is marked on: asked only by its button, and it stays on the phone. */
    private suspend fun whereNow(): Spotted? =
        withContext(Dispatchers.IO) { runCatching { PhoneLocation.fix(applicationContext).first }.getOrNull() }
            ?.let { Spotted(it.lat, it.lon) }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        place(intent)
    }

    companion object {
        const val CHAT = "chat"
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        darkEdgeToEdge()
        if (savedInstanceState == null) place(intent)
        val setup = { startActivity(Intent(this, SignInActivity::class.java)) }
        setContent {
            CompositionLocalProvider(LocalPrivate provides { KeepPrivate() }, LocalWhere provides ::whereNow) {
                if (signedIn.value && !firstRun.value)
                    App(
                        Clients.get(this),
                        wide = false,
                        extra = listOf("Sign-in and permissions" to setup),
                        unlock = ::unlock,
                        hereTalk = hereTalk,
                        onScreen = onScreen,
                        store = PrefsStore(this),
                        stop = Clients.stop(this),
                    )
                else
                    ClarkTheme {
                        KeepPrivate() // the code field too, which is no secret one
                        PhoneSetupFlow(this, resumed.intValue) {
                            firstRun.value = false
                            signedIn.value = hasSession()
                        }
                    }
            }
        }
    }

    override fun onResume() {
        super.onResume()
        val stored = runCatching { SessionStore(this).load() }
        val session = stored.getOrNull()
        // A session the link has not refreshed yet is still the latest: the UI starts on it.
        if (session != null && AccessTokens.latest.value == null) AccessTokens.latest.value = session
        val shown = stored.fold({ it != null }, { true }) // a store error is not signed out (`signedIn`)
        signedIn.value = shown
        if (!shown) firstRun.value = true
        // A force stop ended the link and nothing else starts it. Running already: it reconnects only when a grant
        // changed (back from a settings screen).
        else LinkService.startIfSignedIn(this, LinkService.CAPABILITIES_CHECK)
        resumed.intValue++
        isResumed = true
        Notifications.uiInFront = true
        Motion.reduced.value = !ValueAnimator.areAnimatorsEnabled()
        // The draft outlives the process: put back what was typed if the app was killed
        // meanwhile.
        if (shown) Clients.get(this).retryNow() // in front again: not the rest of a wait of up to 30 s
        if (shown)
            ChatState.of(Clients.get(this)).let { chat ->
                if (!chat.restored && chat.draft.text.isEmpty())
                    prefs().getString("draft", null)?.let { chat.draft = TextFieldValue(it, TextRange(it.length)) }
                chat.restored = true // later the process still holds it: a message sent since must not come back
            }
    }

    override fun onPause() {
        super.onPause()
        isResumed = false
        Notifications.uiInFront = false
        onScreen.value = false
        if (signedIn.value) prefs().edit().putString("draft", ChatState.of(Clients.get(this)).draft.text).apply()
    }

    override fun dispatchTouchEvent(ev: MotionEvent): Boolean {
        if (isResumed) onScreen.value = true
        return super.dispatchTouchEvent(ev)
    }

    private fun prefs() = getSharedPreferences("ui", MODE_PRIVATE)

    /** The phone's own unlock (biometric or the screen lock) before the emergency stop is cleared. */
    private suspend fun unlock(): Boolean = suspendCancellableCoroutine { done ->
        val cancel = CancellationSignal()
        done.invokeOnCancellation { cancel.cancel() }
        BiometricPrompt.Builder(this)
            .setTitle("Resume Clark")
            .setAllowedAuthenticators(Authenticators.BIOMETRIC_STRONG or Authenticators.DEVICE_CREDENTIAL)
            .build()
            .authenticate(
                cancel,
                mainExecutor,
                object : BiometricPrompt.AuthenticationCallback() {
                    override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                        if (done.isActive) done.resume(true)
                    }

                    override fun onAuthenticationError(code: Int, message: CharSequence) {
                        if (done.isActive) done.resume(false)
                    }
                },
            )
    }
}
