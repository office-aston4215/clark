package com.aston4215.clark.ui.desktop

import com.aston4215.clark.ui.Store
import java.io.File
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject

/** What Windows keeps between runs, in `%LOCALAPPDATA%\Clark\ui.json`; a missing or broken file is empty. */
class DesktopUiStore(private val file: File = File(clarkDir(), "ui.json")) : Store {
    private val values: MutableMap<String, JsonPrimitive> = runCatching {
        Json.parseToJsonElement(file.readText())
            .jsonObject
            .mapNotNull { (k, v) -> (v as? JsonPrimitive)?.let { k to it } }
            .toMap()
    }
        .getOrDefault(emptyMap())
        .toMutableMap()

    @Synchronized override fun read(key: String): String? = values[key]?.content

    @Synchronized
    override fun write(key: String, value: String?) {
        if (read(key) == value) return
        if (value == null) values.remove(key) else values[key] = JsonPrimitive(value)
        runCatching { writeWhole(file, JsonObject(values.toMap()).toString()) }
            .onFailure { System.err.println("ui.json not saved: $it") }
    }
}

/** Writes [file] through a temporary one, so a crash or a reader never meets half a file. */
internal fun writeWhole(file: File, text: String) {
    file.parentFile.mkdirs()
    val tmp = File(file.parentFile, file.name + ".tmp")
    tmp.writeText(text)
    Files.move(tmp.toPath(), file.toPath(), StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
}
