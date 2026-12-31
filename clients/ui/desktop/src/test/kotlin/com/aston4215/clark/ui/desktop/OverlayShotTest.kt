package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxScope
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.offset
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.runtime.Composable
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.drawBehind
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.drawscope.scale
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import kotlin.test.Test
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.junit.Assume.assumeTrue

/**
 * The overlay cards at board size (1440 x 852, 1 dp = 1 px) on the boards' stand-in desktop, to set beside boards
 * W-81..W-89: `gradlew :ui-desktop:test --tests *OverlayShotTest*` with CLARK_SHOTS set; out in build/shots/overlay-*.
 */
class OverlayShotTest {
    private val on = System.getenv("CLARK_SHOTS") != null
    private val now = 1_800_000_000_000L

    private fun card(tag: String, kind: String, data: String, came: Long = now) =
        Card(tag, kind, Json.parseToJsonElement(data).jsonObject, came)

    /** The boards' desktop: the radial ground, two windows and (some boards) a taskbar. */
    @Composable
    private fun Desk(taskbar: Boolean, content: @Composable BoxScope.() -> Unit) = ClarkTheme {
        Box(
            Modifier.fillMaxSize().drawBehind {
                val c = Offset(size.width * 0.3f, size.height * 0.2f)
                scale(1f, (0.9f * size.height) / (1.2f * size.width), c) {
                    drawRect(
                        Brush.radialGradient(
                            0f to Color(0xFF1B2230),
                            0.55f to Color(0xFF0B0E14),
                            1f to Color(0xFF050608),
                            center = c,
                            radius = 1.2f * size.width,
                        ),
                        topLeft = Offset(0f, -size.height * 4),
                        size = size.copy(height = size.height * 10),
                    )
                }
            }
        ) {
            Box(
                Modifier.offset(80.dp, 70.dp)
                    .size(560.dp, 360.dp)
                    .background(Color(32, 34, 40, 191), RoundedCornerShape(8.dp))
                    .border(1.dp, C.tint2, RoundedCornerShape(8.dp))
            )
            Box(
                Modifier.offset(420.dp, 200.dp)
                    .size(620.dp, 420.dp)
                    .background(Color(40, 42, 48, 204), RoundedCornerShape(8.dp))
                    .border(1.dp, C.tint2, RoundedCornerShape(8.dp))
            )
            if (taskbar)
                Box(
                    Modifier.align(Alignment.BottomStart)
                        .fillMaxWidth()
                        .height(48.dp)
                        .background(Color(20, 22, 28, 235))
                )
            content()
        }
    }

    private fun desk(name: String, taskbar: Boolean, content: @Composable BoxScope.() -> Unit) =
        shot("overlay-$name", 1440, 852, settleMs = 1200) { Desk(taskbar, content) }

    @Test
    fun cards() {
        assumeTrue("CLARK_SHOTS is not set", on)
        val press: (String) -> Unit = {}
        desk("in-call", false) {
            Box(Modifier.align(Alignment.BottomEnd).padding(16.dp)) {
                InCallCard(
                    card(
                        "talk",
                        "in_call",
                        """{"since":${now - 72_000},"muted":false,"state":"speaking","text":"계약서 회신 기한이 18시입니다. 초안을 지금 읽어 드릴까요?"}""",
                    ),
                    now,
                    { 0.15f },
                    press,
                ) {}
            }
        }
        desk("critical", false) {
            CriticalScreen(
                card(
                    "c",
                    "critical",
                    """{"title":"Someone is signing in to me@gmail.com from a new device","body":"Google 보안 알림: 방금 Windows, 독일 프랑크푸르트에서 로그인 시도가 있었습니다. 본인이 아니라면 비밀번호를 바꾸고 다른 기기를 로그아웃하세요.","time":"14:31","linked":true}""",
                ),
                press,
            )
        }
        desk("critical-no-link", false) {
            CriticalScreen(
                card("c", "critical", """{"title":"Someone is signing in","time":"14:31","linked":false}"""),
                press,
            )
        }
        desk("in-call-connecting", false) {
            Box(Modifier.align(Alignment.BottomEnd).padding(16.dp)) {
                InCallCard(
                    card("talk", "in_call", """{"since":$now,"muted":false,"state":"connecting"}"""),
                    now,
                    press = press,
                ) {}
            }
        }
        desk("notice", true) {
            Box(Modifier.align(Alignment.BottomEnd).padding(end = 16.dp, bottom = 64.dp)) {
                NoticeCard(
                    card(
                        "notice",
                        "notice",
                        """{"until":${now + 3000},"purpose":"Research: export the Q1 vendor sheet from Excel"}""",
                        came = now,
                    ),
                    now,
                )
            }
        }
        val shown =
            System.currentTimeMillis() // the bar runs on the real clock: about half is left when the shot is taken
        desk("notice-half", true) {
            Box(Modifier.align(Alignment.BottomEnd).padding(end = 16.dp, bottom = 64.dp)) {
                NoticeCard(
                    card(
                        "notice",
                        "notice",
                        """{"until":${shown + 3000},"purpose":"Research: export the Q1 vendor sheet from Excel"}""",
                        came = shown,
                    ),
                    shown + 1500,
                )
            }
        }
        desk("pill", true) {
            Box(Modifier.align(Alignment.BottomEnd).padding(end = 16.dp, bottom = 64.dp)) {
                PillCard(
                    card("talk", "pill", """{"since":${now - 72_000},"muted":false,"state":"speaking"}"""),
                    now,
                    { 0.15f },
                    press,
                )
            }
        }
    }
}
