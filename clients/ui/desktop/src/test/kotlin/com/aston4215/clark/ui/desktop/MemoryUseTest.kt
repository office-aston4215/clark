package com.aston4215.clark.ui.desktop

import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import com.aston4215.clark.ui.MemoryAt
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonPrimitive

/** The Memory dialogs used by pointer and keys: what each sends. Their pictures are `build/shots/use-mem-*.png`. */
@OptIn(ExperimentalComposeUiApi::class)
class MemoryUseTest {
    private val fixtures = Fixtures()

    private fun sent(op: String): List<JsonObject> =
        fixtures.calls.filter { it["op"]?.jsonPrimitive?.content == op }.map { it["args"] as JsonObject }

    private fun use(
        name: String,
        at: MemoryAt,
        wide: Boolean = true,
        act: suspend (ImageComposeScene, suspend (String?) -> Unit) -> Unit,
    ) =
        shot("use-mem-$name", if (wide) 1000 else 384, if (wide) 852 else 772, 1500, fixtures, act) {
            Alone(it, at, wide)
        }

    @Test
    fun aDriveFolderIsPickedNotTyped() =
        use("drive", MemoryAt(add = 2)) { scene, settle ->
            scene.click(412, 373)
            settle("use-mem-drive-folders")
            scene.click(704, 449) // the arrow of Contracts: what is opened is the choice
            settle("use-mem-drive-opened")
            assertEquals("f2", sent("ingest.drive_folders").last()["parent"]?.jsonPrimitive?.content)
            scene.click(706, 664)
            settle(null)
            assertEquals(
                """{"target":"drive:f2","account":"me@gmail.com","name":"Contracts"}""",
                sent("ingest.add").single().toString(),
            )
        }

    @Test
    fun aDriveFolderOnThePhone() =
        use("phone-drive", MemoryAt(add = 2), wide = false) { scene, settle ->
            scene.click(202, 303)
            settle("use-mem-phone-drive-folders")
        }

    @Test
    fun anEntityIsEditedByChipsAndMerged() =
        use("entity", MemoryAt(picked = "e-minsu", raised = true)) { scene, settle ->
            scene.click(940, 134)
            settle("use-mem-entity-menu")
            scene.click(880, 170)
            settle(null)
            scene.click(400, 344)
            scene.click(470, 450)
            settle(null)
            scene.type("MK")
            settle("use-mem-entity-edit")
            scene.click(704, 636) // Save takes in the alias that is only typed
            settle(null)
            assertEquals(
                """{"id":"e-minsu","type":"organization","add_aliases":["MK"]}""",
                sent("mem.entity_edit").single().toString(),
            )
        }

    @Test
    fun aMergeSaysWhichEntryStays() =
        use("merge", MemoryAt(picked = "e-minsu", raised = true)) { scene, settle ->
            scene.click(940, 134)
            settle(null)
            scene.click(880, 202)
            settle(null)
            scene.click(490, 408)
            settle(null)
            scene.type("Mi")
            settle(null)
            settle("use-mem-merge-found")
            scene.click(400, 418)
            settle("use-mem-merge-picked")
        }

    @Test
    fun anEntityOnThePhone() =
        use("phone-entity", MemoryAt(picked = "e-minsu", raised = true), wide = false) { scene, settle ->
            scene.click(334, 184)
            settle("use-mem-phone-entity-menu")
            scene.click(270, 230)
            settle("use-mem-phone-entity-edit")
        }
}
