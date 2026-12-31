package com.aston4215.clark.ui

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonPrimitive

/**
 * This data after a [Patch]'s [edits] (shared/src/clark/protocol/patch.py says what each does); null when one does not
 * fit it.
 */
internal fun JsonObject.patched(edits: List<JsonObject>): JsonObject? =
    try {
        edits.fold(this as JsonElement) { data, edit -> edited(data, edit.getValue("path").jsonArray, edit) }
            as JsonObject
    } catch (e: RuntimeException) { // no such key, index or kind of value
        null
    }

private fun edited(node: JsonElement, path: List<JsonElement>, edit: JsonObject): JsonElement {
    if (path.isEmpty()) {
        edit["set"]?.let {
            return it
        }
        edit["append"]?.let {
            return JsonPrimitive(
                node.jsonPrimitive.also { old -> require(old.isString) }.content + it.jsonPrimitive.content
            )
        }
        val at = edit.getValue("at").jsonPrimitive.int
        val end = at + edit.getValue("cut").jsonPrimitive.int
        return JsonArray(
            node.jsonArray.subList(0, at) +
                edit.getValue("put").jsonArray +
                node.jsonArray.subList(end, node.jsonArray.size)
        )
    }
    val rest = path.subList(1, path.size)
    if (node is JsonArray) {
        val at = path[0].jsonPrimitive.int
        return JsonArray(node.toMutableList().also { it[at] = edited(node[at], rest, edit) })
    }
    val key = path[0].jsonPrimitive.content
    val fields = LinkedHashMap(node as JsonObject)
    when {
        rest.isNotEmpty() || "append" in edit || "at" in edit -> fields[key] = edited(node.getValue(key), rest, edit)
        "set" in edit -> fields[key] = edit.getValue("set") // the one edit whose place may be new
        else -> requireNotNull(fields.remove(key))
    }
    return JsonObject(fields)
}
