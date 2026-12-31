package com.aston4215.clark.ui

/**
 * Small texts this device keeps between runs: a file on Windows, the app's private storage on Android. Keys: `outbox`
 * (messages not sent yet), `stop` (a stop no one confirmed), each with a `.for` (the Main PC it is meant for),
 * `chat_open` (Windows), `usage_unit` (what Home's Usage card counts in). A null value removes the key.
 */
interface Store {
    fun read(key: String): String?

    fun write(key: String, value: String?)
}

/**
 * True once when what waits under [key] was meant for another Main PC than [target] (null: not known yet): the caller
 * drops it. What waited before this was kept belongs to the first one seen.
 */
internal fun Store.moved(key: String, target: String?): Boolean {
    val before = read("$key.for")
    if (target == null || before == target) return false
    write("$key.for", target)
    return before != null
}

/** Keeps nothing past the process: tests and pictures. */
class MemoryStore : Store {
    private val values = HashMap<String, String>()

    override fun read(key: String) = values[key]

    override fun write(key: String, value: String?) {
        if (value == null) values.remove(key) else values[key] = value
    }
}
