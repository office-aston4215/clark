@file:OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)

package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.toAwtImage
import androidx.compose.ui.input.pointer.PointerButton
import androidx.compose.ui.input.pointer.PointerButtons
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.LayoutDirection
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.ClarkTheme
import java.awt.image.BufferedImage
import kotlin.coroutines.ContinuationInterceptor
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import org.jetbrains.skia.Bitmap
import org.junit.Assume.assumeTrue

private fun note(tag: String, came: Long = 0, nonce: String = tag, kind: String = "toast", more: String = "") =
    Card(tag, kind, Json.parseToJsonElement("""{"nonce":"$nonce","title":"$tag"$more}""").jsonObject, came)

/** Clark's own notifications (D-GF): the corner, the tray, the dot. */
class NoticesTest {
    private val notices = Notices()

    private fun at(tag: String) = notices.marks.value[tag]?.at

    private val unread
        get() = Notices.unread(notices.marks.value)

    @Test
    fun aNotificationGoesFromTheCornerToTheTrayAndItsDotGoesOnceRead() {
        val card = note("reports")
        notices.update(listOf(card))
        assertEquals(Notices.At.Up, at("reports"))
        assertEquals(0, unread) // in sight: no dot yet
        notices.tuck("reports")
        assertEquals(1, unread)
        notices.update(listOf(card)) // the same show again: it stays where it is
        assertEquals(Notices.At.Tray, at("reports"))
        notices.readAll()
        assertEquals(0, unread)
        assertEquals(Notices.At.Tray, at("reports")) // read, and still in the list
        notices.update(listOf(note("reports", nonce = "2"))) // it changed: a new one
        assertEquals(Notices.At.Up, at("reports"))
        notices.update(emptyList()) // read on another device
        assertTrue(notices.marks.value.isEmpty())
    }

    @Test
    fun aQuietOneGoesStraightToTheTrayWithADot() {
        notices.update(listOf(note("reports", more = ""","quiet":true""")))
        assertEquals(Notices.At.Tray, at("reports"))
        assertEquals(1, unread)
    }

    @Test
    fun aClosedOneLeavesNoDotUntilItChanges() {
        notices.update(listOf(note("stop")))
        notices.dismiss("stop")
        notices.update(listOf(note("stop")))
        assertEquals(Notices.At.Gone, at("stop"))
        assertEquals(0, unread)
    }

    @Test
    fun atMostThreeStandAtTheCornerAndARingAlwaysDoes() {
        notices.update(listOf(note("call", 0, kind = "call")) + (1..5).map { note("a$it", it.toLong()) })
        assertEquals(
            listOf("call", "a3", "a4", "a5"),
            notices.marks.value.filter { it.value.at == Notices.At.Up }.keys.toList(),
        )
        assertEquals(2, unread)
    }

    @Test
    fun theControlNoticeAndATalkNeverGoToTheTray() {
        notices.update(
            listOf(note("notice", kind = "notice"), note("talk", kind = "pill"), note("c", kind = "critical"))
        )
        assertTrue(notices.marks.value.isEmpty())
    }

    private fun scene(
        width: Int,
        height: Int,
        content: @androidx.compose.runtime.Composable () -> Unit,
        use: suspend (render: suspend (Long) -> org.jetbrains.skia.Image) -> Unit,
    ) =
        runBlocking(Dispatchers.Main) {
            val scene =
                ImageComposeScene(width, height, Density(1f), coroutineContext[ContinuationInterceptor]!!) {
                    ClarkTheme(content)
                }
            val start = System.nanoTime()
            try {
                use { ms ->
                    val until = System.nanoTime() + ms * 1_000_000
                    var image = scene.render(System.nanoTime() - start)
                    while (System.nanoTime() < until) {
                        delay(10)
                        image = scene.render(System.nanoTime() - start)
                    }
                    image
                }
            } finally {
                scene.close()
            }
        }

    @Test
    fun theTimeStandsStillUnderThePointer() {
        var held by mutableStateOf(false)
        var done = 0
        scene(10, 10, { Countdown("a", held, 600) { done++ } }) { render ->
            render(200)
            held = true
            render(900) // well over the whole time
            assertEquals(0, done)
            held = false
            render(200)
            assertEquals(0, done) // the rest runs on, not from the start and not at once
            render(400)
            assertEquals(1, done)
        }
    }

    @Test
    fun aCardSaysWhenThePointerIsOnItAndWhatWasClicked() =
        runBlocking(Dispatchers.Main) {
            val did = mutableListOf<String>()
            val hovers = mutableListOf<Boolean>()
            val card = note("stop", more = ""","body":"b","buttons":[{"id":"clear_stop","label":"Resume Clark"}]""")
            val scene =
                ImageComposeScene(TOAST_WIDTH, 160, Density(1f), coroutineContext[ContinuationInterceptor]!!) {
                    ClarkTheme {
                        ToastCard(card, NoticeActions({ c, b -> did += "${c.tag}:$b" }, { did += "close" })) {
                            hovers += it
                        }
                    }
                }
            try {
                suspend fun settle() =
                    repeat(5) {
                        scene.render(System.nanoTime())
                        delay(10)
                    }
                suspend fun click(x: Float, y: Float) {
                    for (type in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) {
                        scene.sendPointerEvent(
                            type,
                            Offset(x, y),
                            buttons = PointerButtons(isPrimaryPressed = type == PointerEventType.Press),
                            button = if (type == PointerEventType.Move) null else PointerButton.Primary,
                        )
                        settle()
                    }
                }
                settle()
                click(60f, 50f) // the card itself
                click(180f, 120f) // its button
                click(TOAST_WIDTH - 25f, 25f) // ×
                assertEquals(listOf("stop:null", "stop:clear_stop", "close"), did)
                assertEquals(true, hovers.last())
                scene.sendPointerEvent(PointerEventType.Exit, Offset(-5f, -5f))
                settle()
                assertEquals(false, hovers.last())
            } finally {
                scene.close()
            }
        }

    @Test
    fun theCardShrinksIntoTheTrayIcon() {
        var tucked by mutableStateOf(false)
        /** The box of the white pixels: left, top, right, bottom. */
        fun box(image: org.jetbrains.skia.Image): List<Int>? {
            val b = Bitmap.makeFromImage(image)
            val lit =
                (0 until 200)
                    .flatMap { y -> (0 until 300).map { x -> x to y } }
                    .filter { (x, y) -> (b.getColor(x, y) ushr 24) > 40 }
            return if (lit.isEmpty()) null
            else
                listOf(lit.minOf { it.first }, lit.minOf { it.second }, lit.maxOf { it.first }, lit.maxOf { it.second })
        }
        scene(
            300,
            200,
            { IntoTray(tucked, { Offset(250f, 190f) }) { Box(Modifier.size(200.dp, 100.dp).background(Color.White)) } },
        ) { render ->
            assertEquals(listOf(0, 0, 199, 99), box(render(50)))
            tucked = true
            val boxes = List(12) { box(render(35)) }.filterNotNull().filter { it[2] - it[0] < 180 }
            assertTrue(boxes.isNotEmpty())
            for ((a, b) in boxes.zipWithNext()) assertTrue(
                b[2] - b[0] <= a[2] - a[0] && b[1] >= a[1],
                "$boxes",
            ) // smaller and lower
            assertEquals(null, box(render(200))) // gone in the icon
        }
    }

    @Test
    fun theTrayIconHasADotWhileUnread() {
        fun corner(dot: Boolean): Int {
            val image = BufferedImage(32, 32, BufferedImage.TYPE_INT_ARGB)
            image.createGraphics().apply {
                drawImage(
                    MarkIcon(Color.White, dot).toAwtImage(Density(2f), LayoutDirection.Ltr, Size(16f, 16f)),
                    0,
                    0,
                    32,
                    32,
                    null,
                )
                dispose()
            }
            return image.getRGB(24, 8)
        }
        assertEquals(0xFFFF453A.toInt(), corner(true)) // C.danger
        assertTrue(corner(false) != corner(true))
    }

    @Test fun windowsSaysHowLongANotificationStays() = assertTrue(noticeMillis() in 1000..300_000)

    /** `CLARK_SHOTS=1 gradlew :ui-desktop:test --tests *NoticesTest*`, build/shots/notices-*. */
    @Test
    fun shots() {
        assumeTrue("CLARK_SHOTS is not set", System.getenv("CLARK_SHOTS") != null)
        val actions = NoticeActions({ _, _ -> }, {})
        val at = System.currentTimeMillis()
        val approval = note("Approval needed · Mail", more = ""","body":"Re: 계약서 검토 to Minsu Kim","at":$at""")
        val stop =
            note(
                "Emergency stop is on",
                more =
                    ""","body":"Agents and device control are stopped.","at":$at,"buttons":[{"id":"clear_stop","label":"Resume Clark"}]""",
            )
        val reports = note("New reports: 3 (1 high)", more = ""","at":$at""")
        val missed =
            note(
                "Missed call from Clark",
                more = ""","body":"Clark will call again.","at":$at,"buttons":[{"id":"0","label":"Call back"}]""",
            )
        shot("notices-corner", 460, 560, 600) {
            ClarkTheme {
                Box(
                    Modifier.fillMaxSize().background(Color(0xFF1B2230)).padding(16.dp),
                    contentAlignment = Alignment.BottomEnd,
                ) {
                    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                        for (c in listOf(stop, approval, reports)) ToastCard(c, actions)
                    }
                }
            }
        }
        shot("notices-call", 460, 260, 600) {
            ClarkTheme {
                Box(
                    Modifier.fillMaxSize().background(Color(0xFF1B2230)).padding(16.dp),
                    contentAlignment = Alignment.BottomEnd,
                ) {
                    CallCard(
                        note("call", kind = "call", more = ""","body":"2 high reports","until":${at + 24_000}"""),
                        at,
                        {},
                    )
                }
            }
        }
        shot("notices-list", 460, 480, 600) {
            ClarkTheme {
                Box(
                    Modifier.fillMaxSize().background(Color(0xFF1B2230)).padding(16.dp),
                    contentAlignment = Alignment.BottomCenter,
                ) {
                    NoticeList(listOf(missed, approval, stop, reports), LIST_HEIGHT, actions)
                }
            }
        }
        shot("notices-dot", 200, 80, 200) {
            androidx.compose.foundation.layout.Row(
                Modifier.fillMaxSize().background(Color(0xFF1C1F26)).padding(20.dp),
                Arrangement.spacedBy(16.dp),
            ) {
                for (n in listOf(16, 24, 32, 40)) androidx.compose.foundation.Image(
                    MarkIcon(Color.White, true),
                    null,
                    Modifier.size(n.dp),
                )
            }
        }
    }
}
