package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.input.pointer.PointerEventType
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.DeviceTab
import com.aston4215.clark.ui.DevicesScreen
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/**
 * The Devices page used by pointer and keys: what each act sends to Clark. Its pictures are
 * `build/shots/use-dev-*.png`.
 */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class DevicesUseTest {
    /** The sample's days as if it had been written today: what lies within a week decides where the rows are. */
    private val fixtures =
        Fixtures(
            edit = { name, text ->
                if ("device" !in name) text
                else
                    (18..20).fold(text) { t, day ->
                        t.replace("2026-12-$day", java.time.LocalDate.now().minusDays(20L - day).toString())
                    }
            }
        )

    private fun sent(op: String): List<JsonObject> =
        fixtures.calls.filter { it["op"]?.jsonPrimitive?.content == op }.map { it["args"] as JsonObject }

    private fun use(
        name: String,
        tab: DeviceTab = DeviceTab.Device,
        wide: Boolean = true,
        act: suspend (ImageComposeScene, suspend (String?) -> Unit) -> Unit,
    ) =
        shot("use-dev-$name", if (wide) 1000 else 384, if (wide) 852 else 1600, 1500, fixtures, act) { client ->
            ClarkTheme {
                CompositionLocalProvider(
                    LocalShell provides Shell(client, client.watch("status"), wide, {}, emptyList(), { true }),
                    LocalMenuButton provides
                        if (wide) null else ({ IconBtn(I.menu, "Open menu", {}, size = 44.dp, iconSize = 20.dp) }),
                ) {
                    Box(Modifier.fillMaxSize().background(C.bg)) { DevicesScreen(client, tab = tab) }
                }
            }
        }

    private fun ImageComposeScene.press(key: Key, shift: Boolean = false) {
        for (t in listOf(KeyEventType.KeyDown, KeyEventType.KeyUp)) sendKeyEvent(
            KeyEvent(key, t, isShiftPressed = shift)
        )
    }

    @Test
    fun stopEndsTheSessionOnceAndNotItsTask() =
        use("stop") { scene, settle ->
            scene.click(378, 128)
            settle("use-dev-stopping")
            scene.click(378, 128)
            settle(null)
            assertEquals("""{"id":"s1"}""", sent("device.session.stop").single().toString())
            assertTrue(sent("task.cancel").isEmpty())
        }

    @Test
    fun healthDataGoesOnlyAfterTheQuestion() =
        use("health") { scene, settle ->
            scene.click(530, 230)
            settle(null) // the phone, which brings Health Connect's
            scene.sendPointerEvent(PointerEventType.Scroll, Offset(760f, 700f), scrollDelta = Offset(0f, 50f))
            settle(null)
            scene.click(872, 793)
            settle("use-dev-health-asked")
            assertTrue(sent("health.clear").isEmpty())
            scene.click(660, 484)
            settle(null)
            assertEquals("{}", sent("health.clear").single().toString())
        }

    @Test
    fun aSessionOpensToItsStepsReadOnce() =
        use("session", DeviceTab.Sessions) { scene, settle ->
            scene.click(200, 547)
            settle("use-dev-session-open")
            scene.click(200, 547)
            settle(null)
            assertEquals("""{"id":"s2"}""", sent("device.session").single().toString())
        }

    @Test
    fun aPlaceSpeaksOrNotAndAnEditLeavesThatAlone() =
        use("places", DeviceTab.Places) { scene, settle ->
            scene.click(820, 603)
            settle("use-dev-places-switched")
            assertEquals(
                """{"name":"Pangyo office","lat":37.4012,"lon":127.1086,"radius":150,"speak":false}""",
                sent("device.place.add").single().toString(),
            )
            scene.click(924, 603)
            settle(null)
            scene.click(765, 479)
            settle(null)
            scene.press(Key.MoveEnd)
            repeat(3) { scene.press(Key.Backspace) }
            scene.type("200")
            settle("use-dev-places-edit")
            scene.click(924, 697)
            settle(null)
            assertEquals(
                Json.parseToJsonElement("""{"name":"Pangyo office","lat":37.4012,"lon":127.1086,"radius":200.0}"""),
                sent("device.place.add").last(),
            )
            assertEquals(2, sent("device.place.add").size)
        }

    private fun ImageComposeScene.drag(from: Offset, to: Offset) {
        sendPointerEvent(PointerEventType.Move, from)
        sendPointerEvent(PointerEventType.Press, from)
        for (i in 1..4) sendPointerEvent(
            PointerEventType.Move,
            from + (to - from) * (i / 4f),
            buttons = androidx.compose.ui.input.pointer.PointerButtons(isPrimaryPressed = true),
        )
        sendPointerEvent(PointerEventType.Release, to)
    }

    @Test
    fun theWheelZoomsAndTheArrowKeysMoveThePin() =
        use("place-keys", DeviceTab.Places) { scene, settle ->
            scene.click(890, 460)
            settle(null)
            scene.click(830, 215)
            settle(null)
            scene.type("Library")
            settle(null)
            scene.sendPointerEvent(PointerEventType.Scroll, Offset(349f, 426f), scrollDelta = Offset(0f, -2f))
            settle(null) // one level nearer
            scene.click(449, 426)
            settle(null) // the click gives the map the keys
            repeat(5) { scene.press(Key.DirectionRight) }
            settle("use-dev-place-keys")
            scene.click(908, 697)
            settle(null)
            val degrees = 140 * 360 / (256 * Math.pow(2.0, 16.5))
            assertEquals(
                127.1104 + degrees,
                sent("device.place.add").single()["lon"].toString().toDouble(),
                6e-5,
            ) // each step is kept to five decimals
        }

    @Test
    fun aNewPlaceIsWhereThePinWasPut() =
        use("place-new", DeviceTab.Places) { scene, settle ->
            scene.click(890, 460)
            settle(null) // Add place: the map opens round Home (37.3912, 127.1104), in the middle (349, 426)
            scene.click(908, 697)
            settle(null)
            assertTrue(sent("device.place.add").isEmpty()) // neither a name nor a pin
            scene.click(830, 215)
            settle(null)
            scene.type("Library")
            settle(null)
            scene.click(449, 426)
            settle("use-dev-place-marked") // 100 dp east
            scene.drag(Offset(200f, 600f), Offset(260f, 560f))
            settle(null) // the ground, not the pin
            scene.drag(Offset(509f, 370f), Offset(509f, 270f))
            settle("use-dev-place-dragged") // the pin, by its head, 100 dp north
            scene.click(908, 697)
            settle(null)
            val a = sent("device.place.add").single()
            assertEquals("Library" to "150.0", a["name"]!!.jsonPrimitive.content to a["radius"].toString())
            val degrees = 100 * 360 / (256 * Math.pow(2.0, 15.5)) // of 100 dp at the zoom it opens with
            assertEquals(127.1104 + degrees, a["lon"].toString().toDouble(), 2e-5)
            assertEquals(37.3912 + degrees * Math.cos(Math.toRadians(37.3912)), a["lat"].toString().toDouble(), 2e-5)
        }

    @Test
    fun anAddressIsSearchedOnRequestOnly() =
        use("place-search", DeviceTab.Places) { scene, settle ->
            scene.click(890, 460)
            settle(null)
            scene.click(830, 215)
            settle(null)
            scene.type("Office")
            scene.click(300, 151)
            settle(null)
            scene.type("Hwangsaeul-ro 24")
            settle(null)
            assertTrue(sent("device.place.search").isEmpty()) // nothing goes out while it is typed
            scene.click(625, 151)
            settle("use-dev-place-found")
            assertEquals("""{"text":"Hwangsaeul-ro 24"}""", sent("device.place.search").single().toString())
            scene.click(300, 200)
            settle("use-dev-place-picked")
            scene.click(908, 697)
            settle(null)
            val a = sent("device.place.add").single()
            assertEquals("37.3839" to "127.1235", a["lat"].toString() to a["lon"].toString())
        }

    @Test
    fun aRecipeShowsItsSteps() =
        use("recipe", DeviceTab.Recipes) { scene, settle ->
            scene.click(845, 508)
            settle("use-dev-recipe-open")
            assertEquals(1, sent("device.recipe").size)
        }

    @Test
    fun aCredentialLeavesSealed() =
        use("cred", DeviceTab.Credentials) { scene, settle ->
            scene.click(890, 460)
            settle(null)
            for ((x, y, text) in listOf(Triple(350, 337, "https://Netflix.com/login"), Triple(630, 429, "hunter2"))) {
                scene.click(x, y)
                settle(null)
                scene.type(text)
                settle(null)
            }
            settle("use-dev-cred-typed")
            scene.click(726, 703) // Add takes in the site that is only typed
            settle("use-dev-cred-added")
            val a = sent("cred.add").single()
            assertEquals("netflix", a["name"]?.jsonPrimitive?.content)
            assertEquals("""["netflix.com"]""", a["sites"].toString())
            assertTrue(a.getValue("password").jsonObject.getValue("sealed").jsonPrimitive.content.isNotEmpty())
            assertTrue(fixtures.calls.none { "hunter2" in it.toString() })
        }

    @Test
    fun thePhoneOpensPlacesAndComesBack() =
        use("phone", wide = false) { scene, settle ->
            scene.click(150, 1292)
            settle("use-dev-phone-places")
            scene.click(272, 254)
            settle("use-dev-phone-switched")
            assertEquals("false", sent("device.place.add").single()["speak"].toString())
            scene.click(350, 28)
            settle(null) // Add place: a screen of its own, and Back leads to the list
            scene.click(190, 300)
            settle("use-dev-phone-marked")
            scene.click(30, 28)
            settle(null)
            assertEquals(1, sent("device.place.add").size)
            scene.click(30, 28)
            settle(null)
            scene.click(340, 240)
            settle("use-dev-phone-back") // Stop, only on the devices
            assertEquals(1, sent("device.session.stop").size)
        }
}

@OptIn(ExperimentalComposeUiApi::class)
internal fun ImageComposeScene.click(x: Int, y: Int) {
    for (t in listOf(PointerEventType.Move, PointerEventType.Press, PointerEventType.Release)) sendPointerEvent(
        t,
        Offset(x.toFloat(), y.toFloat()),
    )
}

@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
internal fun ImageComposeScene.type(text: String) {
    for (c in text) sendKeyEvent(
        KeyEvent(
            Key.Unknown,
            KeyEventType.Unknown,
            codePoint = c.code,
            nativeEvent =
                java.awt.event.KeyEvent(
                    java.awt.Canvas(),
                    java.awt.event.KeyEvent.KEY_TYPED,
                    0,
                    0,
                    java.awt.event.KeyEvent.VK_UNDEFINED,
                    c,
                ),
        )
    )
}
