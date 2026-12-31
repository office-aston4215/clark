package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.ClearStopSheet
import com.aston4215.clark.ui.CriticalScreen
import com.aston4215.clark.ui.InCallScreen
import com.aston4215.clark.ui.IncomingCallScreen
import kotlin.test.Test
import org.junit.Assume.assumeTrue

/**
 * The phone's native full-screen boards (A-30, A-31, A-32, A-38) at 384 x 832, the boards' 36 status bar and 34 home
 * bar kept free as the system's. Runs only with CLARK_SHOTS set; out in build/shots/phone-*.png.
 */
class PhoneOverlaysShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null
    private val bars = PaddingValues(top = 36.dp, bottom = 34.dp)

    @Test
    fun boards() {
        assumeTrue("CLARK_SHOTS is not set", on)
        shot("phone-call-incoming", 384, 832) { ClarkTheme { IncomingCallScreen("2 high reports", {}, {}, {}, bars) } }
        shot("phone-in-call", 384, 832) {
            ClarkTheme {
                InCallScreen(
                    "01:12",
                    "Your reply to the contract is due at 18:00. Shall I read you the draft now?",
                    speaker = true,
                    bluetooth = false,
                    muted = false,
                    {},
                    {},
                    {},
                    {},
                    bars,
                )
            }
        }
        shot("phone-in-call-connecting", 384, 832) {
            ClarkTheme {
                InCallScreen(null, null, speaker = false, bluetooth = null, muted = false, null, null, null, {}, bars)
            }
        }
        shot("phone-critical", 384, 832) {
            ClarkTheme {
                CriticalScreen(
                    "Someone is signing in to me@gmail.com from a new device",
                    "A sign-in from Windows in Frankfurt, Germany just now. If it was not you, change your password.",
                    "Clark · 14:31",
                    {},
                    {},
                    bars,
                )
            }
        }
        shot("phone-clear-stop", 384, 832) {
            ClarkTheme { Box(Modifier.fillMaxSize().background(C.bg)) { ClearStopSheet({}, {}) } }
        }
    }
}
