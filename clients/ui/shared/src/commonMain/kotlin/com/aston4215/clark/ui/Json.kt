package com.aston4215.clark.ui

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.doubleOrNull
import kotlinx.serialization.json.intOrNull
import kotlinx.serialization.json.longOrNull

// Reading the views' JSON and writing op arguments; numbers as the boards print them.

/** A JSON field as text, or null when absent or not a primitive. */
fun JsonObject.str(key: String): String? = (this[key] as? JsonPrimitive)?.contentOrNull

fun JsonObject.flag(key: String): Boolean = (this[key] as? JsonPrimitive)?.booleanOrNull == true

fun JsonObject.obj(key: String): JsonObject? = this[key] as? JsonObject

fun JsonObject.rows(key: String): List<JsonObject> =
    (this[key] as? JsonArray)?.filterIsInstance<JsonObject>() ?: emptyList()

internal fun JsonObject.int(key: String): Int = (this[key] as? JsonPrimitive)?.intOrNull ?: 0

internal fun JsonObject.long(key: String): Long? = (this[key] as? JsonPrimitive)?.longOrNull

internal fun JsonObject.num(key: String): Double? = (this[key] as? JsonPrimitive)?.doubleOrNull

/** A JSON array of text as strings (nulls left out). */
fun strings(o: JsonObject, key: String): List<String> =
    (o[key] as? JsonArray)?.mapNotNull { (it as? JsonPrimitive)?.contentOrNull } ?: emptyList()

/** Op arguments from pairs; a null value is left out. */
fun args(vararg pairs: Pair<String, Any?>): JsonObject =
    JsonObject(
        pairs
            .mapNotNull { (k, v) ->
                when (v) {
                    null -> null
                    is JsonElement -> k to v
                    is Boolean -> k to JsonPrimitive(v)
                    is Number -> k to JsonPrimitive(v)
                    else -> k to JsonPrimitive(v.toString())
                }
            }
            .toMap()
    )

/** A JSON object typed by the owner; null when it is not one. */
fun jsonObject(text: String): JsonObject? = runCatching { Json.parseToJsonElement(text) as? JsonObject }.getOrNull()

/** 2384 -> "2,384". */
internal fun grouped(n: Long): String = n.toString().reversed().chunked(3).joinToString(",").reversed()

internal fun grouped(n: Int): String = grouped(n.toLong())

/** Tokens as the boards write them: 141.8M, 31.0M, 2.2M, 850.0K. */
internal fun tokens(n: Long): String =
    when {
        n >= 1_000_000_000 -> "${tenths(n / 100_000_000)}B"
        n >= 1_000_000 -> "${tenths(n / 100_000)}M"
        n >= 1_000 -> "${tenths(n / 100)}K"
        else -> n.toString()
    }

private fun tenths(t: Long) = "${t / 10}.${t % 10}"

/** "1 key", "3 keys": a count and its noun. */
internal fun plural(n: Int, one: String, many: String = one + "s"): String = "$n ${if (n == 1) one else many}"

/** "clark, mail and research"; null for none. */
internal fun named(slugs: List<String>): String? =
    when (slugs.size) {
        0 -> null
        1 -> slugs[0]
        else -> slugs.dropLast(1).joinToString(", ") + " and " + slugs.last()
    }
