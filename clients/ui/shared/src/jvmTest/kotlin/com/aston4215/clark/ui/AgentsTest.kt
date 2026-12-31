package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

class AgentsTest {
    @Test
    fun modelPairSplitsAtTheFirstSlash() {
        assertEquals(args("provider" to "openai", "model" to "org/llama"), modelPair(" openai/org/llama "))
        assertNull(modelPair("claude-opus"))
        assertNull(modelPair("anthropic/"))
    }

    @Test
    fun argsLeaveNullsOut() {
        assertEquals(JsonObject(emptyMap()), args("note" to null))
        assertEquals("""{"a":true,"n":1,"s":"x"}""", args("a" to true, "n" to 1, "s" to "x").toString())
    }

    @Test
    fun agentsAreShownByGroupUngroupedFirst() {
        val view =
            Json.parseToJsonElement(
                    """{"agents":[{"slug":"b","group":"ops"},{"slug":"a","group":null},{"slug":"c","group":"ops"}]}"""
                )
                .jsonObject
        assertEquals(
            listOf("" to listOf("a"), "ops" to listOf("b", "c")),
            byGroup(view).map { (g, rows) -> g to rows.map { it.str("slug") } },
        )
        assertNull(jsonObject("[1]"))
        assertEquals(listOf("x", "y"), strings(Json.parseToJsonElement("""{"l":["x",null,"y"]}""").jsonObject, "l"))
    }
}

class ModelsTest {

    @Test
    fun aSecretIsSealedToTheWelcomeKey() {
        val (private, public) = newSealKey()
        assertEquals("sk-1", unsealed(private, sealTo(public, "sk-1")))
    }
}
