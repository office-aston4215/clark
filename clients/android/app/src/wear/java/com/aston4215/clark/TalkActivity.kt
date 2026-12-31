package com.aston4215.clark

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.Bundle
import android.os.PowerManager
import android.view.WindowManager
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.lifecycleScope
import androidx.lifecycle.repeatOnLifecycle
import androidx.wear.compose.material3.MaterialTheme
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.signedIn
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.voice.CallActivity
import com.aston4215.clark.voice.CallService
import com.aston4215.clark.voice.TalkNow
import com.aston4215.clark.voice.Talking
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withTimeoutOrNull

/**
 * The watch app's one activity: the launcher, the assistant's and Knock knock's. Opening it is opening a talk, and a
 * talk heard here ends with it: the microphone is never open unseen.
 */
class TalkActivity : ComponentActivity() {
    private var signed by mutableStateOf(false)
    private var unsigned by
        mutableStateOf(false) // this opening found no session: it starts no talk, even once there is one
    private var rationale by mutableStateOf(false) // the system asks why health data is read: no talk
    private var refused by mutableStateOf(false) // Clark opened it: it starts no talk and shows none
    private var opening by mutableIntStateOf(0) // counts the openings of this instance: each shows the talk page
    private var wanted = true // this opening's talk was not asked for yet
    private var asking: Job? = null // it was, and has not come yet
    private var had = false // it came
    private var away = false // and was heard on another device last
    private var settings = false // the settings page is shown

    /** The screen going dark by a palm or a button: the app may stay on it, dimmed, so `onStop` does not come. */
    private val light =
        object : BroadcastReceiver() {
            override fun onReceive(context: Context, intent: Intent) {
                look()
                if (intent.action == Intent.ACTION_SCREEN_OFF) leave()
                else if (lifecycle.currentState.isAtLeast(Lifecycle.State.RESUMED)) enter()
            }
        }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        savedInstanceState?.let {
            wanted = it.getBoolean(WANTED)
            had = it.getBoolean(HAD)
            unsigned = it.getBoolean(UNSIGNED)
            refused = it.getBoolean(REFUSED)
        }
        rationale = intent.action == Intent.ACTION_VIEW_PERMISSION_USAGE
        if (savedInstanceState == null && !rationale) wanted = owners()
        setContent {
            ClarkTheme {
                MaterialTheme {
                    val talk by TalkNow.state.collectAsState()
                    LaunchedEffect(signed) { // the phone may add this watch while it says so
                        if (!signed)
                            repeatOnLifecycle(Lifecycle.State.RESUMED) {
                                while (!signed) {
                                    delay(1000)
                                    enter()
                                }
                            }
                    }
                    when {
                        rationale -> Line("Clark reads your heart rate and steps so that you can ask about them")
                        !signed -> Line("Add this watch in Clark on your phone")
                        unsigned -> Line("Added. Open Clark again to talk.")
                        refused -> Line("No talk was started. Open Clark again to talk.")
                        else ->
                            WatchApp(
                                talk,
                                opening,
                                ::follow,
                                onEnd = {
                                    asking?.cancel()
                                    TalkNow.end()
                                    finish()
                                },
                            ) {
                                SettingsPage(this@TalkActivity, ::signedOut)
                            }
                    }
                }
            }
        }
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        val why = intent.action == Intent.ACTION_VIEW_PERMISSION_USAGE
        // Any app can send it: its text must not cover an open microphone.
        if (why && (TalkNow.state.value != null || asking?.isActive == true)) return
        setIntent(intent) // a recreated activity reads it again
        rationale = why
        unsigned = false
        refused = false
        wanted = why || owners()
        opening++
        look()
    }

    /**
     * Whether the owner opens it. Clark's use of the watch ends either way: the owner's next touch is for the talk, and
     * Clark's next tap must not land on it. Clark's own opening (its icon, a notification, the way back from the
     * settings) opens no microphone: a talk already heard here goes on, else only a line is shown.
     */
    private fun owners(): Boolean {
        val owner = Form.ownerOpens()
        LinkService.takeBack?.invoke(owner)
        if (owner) return true
        Form.pending = null
        val talk = TalkNow.state.value
        if (asking?.isActive == true || talk != null && talk.movedTo == null) return false
        refused = true
        settings = false
        look()
        return false
    }

    /** Whether the talk can be seen here now: started (all callers are), lit, and the talk page is what it shows. */
    private fun look() {
        if (rationale || !signed || unsigned || refused || !getSystemService(PowerManager::class.java).isInteractive)
            Form.screen.compareAndSet(this, null)
        else if (!isFinishing) Form.screen.value = this
    }

    override fun onStart() {
        super.onStart()
        registerReceiver(light, IntentFilter(Intent.ACTION_SCREEN_OFF).apply { addAction(Intent.ACTION_SCREEN_ON) })
        look()
    }

    override fun onResume() {
        super.onResume()
        enter()
    }

    private fun enter() {
        signed = signedIn()
        if (!signed) unsigned = true else LiveHealth.apply(this) // a permission may have been given since
        look()
        // After "Add watch" a refused start leaves nothing else to start the link (as UiActivity on the phone).
        LinkService.startIfSignedIn(this, LinkService.CAPABILITIES_CHECK)
        if (wanted && signed && Form.screen.value === this) begin() // on a dark watch: once it is lit
    }

    override fun onStop() {
        super.onStop()
        unregisterReceiver(light)
        if (isChangingConfigurations) { // the next instance goes on
            wanted = wanted || asking?.isActive == true
            return
        }
        val seen = Form.screen.value
        if (seen != null && seen !== this) return // a newer instance shows the talk already
        Form.screen.value = null
        leave()
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putBoolean(WANTED, wanted)
        outState.putBoolean(HAD, had)
        outState.putBoolean(UNSIGNED, unsigned)
        outState.putBoolean(REFUSED, refused)
    }

    private fun begin() {
        wanted = false
        if (!owners()) return // again: it may have waited for a watch that Clark lit
        val about = Form.takeAbout()
        CallService.shown.value?.let { call -> // it rings or is answered: its screen, not a second talk
            besideCall(call, about)?.let { LinkService.talkKey?.invoke(it) }
            startActivity(Intent(this, CallActivity::class.java))
            return finish()
        }
        if (TalkNow.state.value != null) { // one already open goes on
            about?.let { LinkService.talkKey?.invoke(it) }
            return
        }
        had = false
        keepOn(true)
        val network = Form.network(this).apply { want() }
        asking?.cancel()
        asking = lifecycleScope.launch {
            network.ready()
            val outbox = Outbox.open(applicationContext)
            var up =
                withTimeoutOrNull(LINK_MS) {
                    while (!outbox.connected) delay(100)
                    true
                } ?: false
            if (up) {
                LinkService.talkKey?.invoke(about)
                // `follow` cancels this when the talk comes; after the whole time PhoneVoice has said why in a toast. A
                // link that drops is down for a second at least.
                up = withTimeoutOrNull(ANSWER_MS) { while (outbox.connected) delay(250) } == null
            }
            if (!up)
                Toast.makeText(this@TalkActivity, "Not connected to Clark. No talk was started.", Toast.LENGTH_LONG)
                    .show()
            keepOn(false)
            if (!settings) finish()
        }
    }

    /** What is shown changed: the talk or the page. A newer change cancels it. */
    private suspend fun follow(talk: Talking?, settings: Boolean) {
        val back = this.settings && !settings
        this.settings = settings
        mute.show(settings, talk)
        when {
            talk != null -> {
                had = true
                away = talk.movedTo != null
                asking?.cancel()
                keepOn(!away)
            }
            asking?.isActive == true -> {}
            back -> begin() // the talk ended while the settings were open
            settings -> keepOn(false)
            had -> { // ended here, elsewhere, or by silence
                if (away) { // or only the link dropped: the server then tells of the moved talk again
                    delay(500) // the link's state follows the talk's by a moment, and its next try comes after a second
                    if (LinkService.linkState.value != R.string.connected) delay(BACK_MS)
                }
                finish()
            }
        }
    }

    /** Out of sight: a talk heard here ends, and so does one still being asked for. One on another device goes on. */
    private fun leave() {
        asking?.cancel()
        val talk = TalkNow.state.value
        if (talk != null && (talk.movedTo != null || talk.callId != null)) return
        TalkNow.end()
        if (!settings) finish() // a system page opened from the settings comes back to them
    }

    private fun signedOut() {
        had = false
        settings = false
        signed = false
        unsigned = true
        look()
    }

    private fun keepOn(on: Boolean) {
        val flag = WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON
        if (on) window.addFlags(flag) else window.clearFlags(flag)
    }

    private companion object {
        const val WANTED = "wanted"
        const val HAD = "had"
        const val UNSIGNED = "unsigned"
        const val REFUSED = "refused"
        const val LINK_MS = 5_000L // for the link, after the network
        const val ANSWER_MS = 15_000L // for the talk, after it was asked for
        const val BACK_MS = 10_000L
        val mute = PageMute { TalkNow.mute(it) } // outlives a recreated activity
    }
}
