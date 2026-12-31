package com.aston4215.clark.ui

import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.contentOrNull

// What a tool call does, in words: an approval, the policy that asks for it, a task's record and the notifications all
// say the same. A tool that has no words here is shown by its own name, so nothing is hidden.

/** [action] before the call ("Send email"), [done] after it; [tail]: what it acts on, from its arguments. */
private class Words(val service: String, val action: String, val done: String, val tail: (JsonObject) -> String?)

private val none: (JsonObject) -> String? = { null }

/** The first of [keys] that has a value, after [lead]. */
private fun of(lead: String, vararg keys: String): (JsonObject) -> String? = { a ->
    keys.firstNotNullOfOrNull { value(a, it) }?.let { "$lead $it" }
}

private fun about(lead: String, key: String): (JsonObject) -> String? = { a -> value(a, key)?.let { "$lead “$it”" } }

/** A file or a folder by its last name; the whole path is among the call's details. */
private fun file(lead: String, key: String): (JsonObject) -> String? = { a ->
    value(a, key)?.let { "$lead ${it.trimEnd('\\', '/').substringAfterLast('\\').substringAfterLast('/')}" }
}

private fun value(a: JsonObject, key: String): String? =
    when (val v = a[key]) {
            null,
            JsonNull -> null
            is JsonPrimitive -> v.contentOrNull
            is JsonArray -> v.mapNotNull { (it as? JsonPrimitive)?.contentOrNull }.joinToString(", ")
            else -> null
        }
        ?.let(::oneLine)
        ?.ifEmpty { null }

/** Text from an Agent on one line, without the characters that could turn or hide what stands beside it. */
private fun oneLine(text: String): String =
    text
        .map { if (it.isWhitespace()) ' ' else it }
        .filter { !it.isISOControl() && it.category != CharCategory.FORMAT }
        .joinToString("")
        .trim()

private val WORDS: Map<String, Words> =
    mapOf(
        "gmail_send" to Words("Gmail", "Send email", "Sent email", of("to", "to")),
        "gmail_search" to Words("Gmail", "Search email", "Searched email", about("for", "query")),
        "gmail_read" to Words("Gmail", "Read an email", "Read an email", none),
        "gmail_labels" to Words("Gmail", "Change email labels", "Changed email labels", of("to", "add")),
        "calendar_list" to Words("Calendar", "Read events", "Read events", about("for", "query")),
        "calendar_create" to Words("Calendar", "Create an event", "Created an event", about("named", "summary")),
        "calendar_update" to Words("Calendar", "Change an event", "Changed an event", none),
        "calendar_delete" to Words("Calendar", "Delete an event", "Deleted an event", none),
        "drive_search" to Words("Drive", "Search Drive", "Searched Drive", about("for", "query")),
        "drive_read" to Words("Drive", "Read a Drive file", "Read a Drive file", none),
        "drive_write" to Words("Drive", "Write a Drive file", "Wrote a Drive file", about("named", "name")),
        "drive_move" to Words("Drive", "Move a Drive file", "Moved a Drive file", none),
        "drive_delete" to Words("Drive", "Delete a Drive file", "Deleted a Drive file", none),
        "file_read" to Words("Files", "Read a file", "Read a file", file("named", "path")),
        "file_list" to Words("Files", "List a folder", "Listed a folder", file("named", "path")),
        "file_search" to Words("Files", "Search files", "Searched files", about("for", "glob")),
        "file_write" to Words("Files", "Write a file", "Wrote a file", file("named", "path")),
        "file_copy" to Words("Files", "Copy a file", "Copied a file", file("named", "src")),
        "file_move" to Words("Files", "Move or rename a file", "Moved or renamed a file", file("named", "src")),
        "file_mkdir" to Words("Files", "Create a folder", "Created a folder", file("named", "path")),
        "file_delete" to Words("Files", "Delete a file", "Deleted a file", file("named", "path")),
        "bash" to Words("Terminal", "Run a command", "Ran a command", about("", "command")),
        "web_search" to Words("Web", "Search the web", "Searched the web", about("for", "query")),
        "web_fetch" to Words("Web", "Read a web page", "Read a web page", of("at", "url")),
        "browser_open" to Words("Browser", "Open a website", "Opened a website", of("at", "url")),
        "browser_read" to Words("Browser", "Read the page", "Read the page", none),
        "browser_click" to Words("Browser", "Click on a page", "Clicked on a page", none),
        "browser_type" to Words("Browser", "Type on a page", "Typed on a page", about("", "text")),
        "browser_key" to Words("Browser", "Press a key on a page", "Pressed a key on a page", of("", "key")),
        "browser_scroll" to Words("Browser", "Scroll the page", "Scrolled the page", none),
        "browser_upload" to Words("Browser", "Upload files", "Uploaded files", file("named", "paths")),
        "browser_download" to Words("Browser", "Download a file", "Downloaded a file", file("to", "folder")),
        "browser_screenshot" to Words("Browser", "Take a screenshot", "Took a screenshot", none),
        "browser_tabs" to Words("Browser", "Manage browser tabs", "Managed browser tabs", none),
        "browser_dialog" to Words("Browser", "Answer a page's dialog", "Answered a page's dialog", none),
        "browser_credentials" to Words("Browser", "List credentials", "Listed credentials", none),
        "browser_credential" to Words("Browser", "Use a credential", "Used a credential", of("", "credential")),
        "browser_owner" to
            Words("Browser", "Request a step in the browser", "Requested a step in the browser", about("", "step")),
        "device_list" to Words("Device use", "List devices", "Listed devices", none),
        "device_look" to Words("Device use", "Read a device's screen", "Read a device's screen", of("on", "device")),
        "device_task" to Words("Device use", "Operate a device", "Operated a device", about("to", "goal")),
        "recipe_rm" to Words("Device use", "Delete a device recipe", "Deleted a device recipe", about("named", "name")),
        "phone_notifications" to Words("Phone", "Read notifications", "Read notifications", of("of", "app")),
        "phone_location" to Words("Phone", "Read the phone's location", "Read the phone's location", none),
        "phone_notification_reply" to
            Words("Phone", "Reply to a notification", "Replied to a notification", about("with", "text")),
        "phone_notification_dismiss" to Words("Phone", "Dismiss a notification", "Dismissed a notification", none),
        "health_read" to Words("Health", "Read health data", "Read health data", of("on", "kind")),
        "health_measure" to Words("Health", "Measure the heart rate", "Measured the heart rate", none),
        "memory_search" to Words("Memory", "Search memory", "Searched memory", about("for", "query")),
        "memory_get" to Words("Memory", "Read a memory", "Read a memory", none),
        "memory_conflicts" to Words("Memory", "List memory conflicts", "Listed memory conflicts", none),
        "memory_write" to Words("Memory", "Save a memory", "Saved a memory", about("", "content")),
        "memory_delete" to Words("Memory", "Delete a memory", "Deleted a memory", none),
        "memory_resolve" to Words("Memory", "Resolve a memory conflict", "Resolved a memory conflict", none),
        "memory_confirm" to Words("Memory", "Confirm a memory", "Confirmed a memory", none),
        "document_get" to Words("Memory", "Read a document", "Read a document", none),
        "document_write" to Words("Memory", "Save a document", "Saved a document", about("named", "title")),
        "entity_get" to Words("Memory", "Read an entry", "Read an entry", about("named", "name")),
        "entity_list" to Words("Memory", "List entries", "Listed entries", about("with", "name_contains")),
        "entity_merge" to Words("Memory", "Merge two entries", "Merged two entries", none),
        "entity_edit" to Words("Memory", "Edit an entry", "Edited an entry", about("named", "name")),
        "entity_rm" to Words("Memory", "Delete an entry", "Deleted an entry", none),
        "relation_add" to Words("Memory", "Add a relation", "Added a relation", none),
        "relation_rm" to Words("Memory", "Delete a relation", "Deleted a relation", none),
        "message_send" to Words("Agents", "Message an agent", "Messaged an agent", of("named", "to")),
        "task_split" to Words("Agents", "Delegate a task", "Delegated a task", about("named", "title")),
        "task_done" to Words("Agents", "Complete the task", "Completed the task", none),
        "task_failed" to Words("Agents", "Report the task as failed", "Reported the task as failed", none),
        "task_tree" to Words("Agents", "Read the tasks", "Read the tasks", none),
        "task_cancel" to Words("Agents", "Cancel a task", "Cancelled a task", none),
        "tell_manager" to Words("Agents", "Report to the manager", "Reported to the manager", none),
        "agent_list" to Words("Agents", "List agents", "Listed agents", none),
        "agent_add" to Words("Agents", "Create an agent", "Created an agent", about("named", "name")),
        "agent_edit" to Words("Agents", "Change an agent", "Changed an agent", of("named", "slug")),
        "route_set" to Words("Agents", "Allow delegation", "Allowed delegation", of("to", "to")),
        "route_rm" to Words("Agents", "Remove delegation", "Removed delegation", of("to", "to")),
        "trigger_add" to Words("Agents", "Create a trigger", "Created a trigger", of("of type", "kind")),
        "trigger_list" to Words("Agents", "List triggers", "Listed triggers", none),
        "trigger_rm" to Words("Agents", "Delete a trigger", "Deleted a trigger", none),
        "approvals_pending" to Words("Agents", "List pending approvals", "Listed pending approvals", none),
        "approval_decide" to Words("Agents", "Answer an approval", "Answered an approval", none),
        "work_report" to Words("Agents", "Read the work report", "Read the work report", none),
        "system_status" to Words("Clark", "Read the system status", "Read the system status", none),
        "call_start" to Words("Clark", "Call you", "Called you", about("about", "reason")),
        "call_end" to Words("Clark", "End a call", "Ended a call", none),
        "report_show" to Words("Clark", "Show a report", "Showed a report", file("named", "path")),
    )

/** The server and the tool of an MCP tool's name, in either form: `mcp.<server>.<tool>` or `mcp__<server>__<tool>`. */
private fun mcp(name: String): Pair<String, String>? {
    val rest =
        when {
            name.startsWith("mcp.") -> name.removePrefix("mcp.").split(".", limit = 2)
            name.startsWith("mcp__") -> name.removePrefix("mcp__").split("__", limit = 2)
            else -> return null
        }
    return if (rest.size == 2 && rest.all(String::isNotEmpty)) rest[0] to rest[1] else null
}

private fun spaced(name: String) =
    oneLine(name.replace('_', ' ').replace('-', ' ').replace(Regex("([a-z])([A-Z])"), "$1 $2"))
        .lowercase()
        .replaceFirstChar(Char::uppercaseChar)

/** What the tool belongs to: "Gmail", "Files", an MCP server's name; "Other" for one without words here. */
internal fun toolService(name: String): String =
    WORDS[name]?.service ?: mcp(name)?.let { oneLine(it.first).replaceFirstChar(Char::uppercaseChar) } ?: "Other"

/** What the tool does, as a title: "Send email". */
fun toolAction(name: String): String = WORDS[name]?.action ?: mcp(name)?.let { spaced(it.second) } ?: oneLine(name)

private const val TAIL = 60

/**
 * One call as a sentence: "Send email to minsu@acme.com", or [done] "Sent email to minsu@acme.com". An MCP tool's says
 * its server too. What it acts on is cut at [TAIL] characters: a page that asks for a decision shows all arguments.
 */
fun toolSentence(name: String, args: JsonObject?, done: Boolean = false): String {
    val w = WORDS[name] ?: return toolAction(name) + (mcp(name)?.let { " in ${toolService(name)}" }.orEmpty())
    val tail = w.tail(args ?: EMPTY)?.trim()?.let { if (it.length > TAIL) it.take(TAIL - 1).trimEnd() + "…" else it }
    return listOfNotNull(if (done) w.done else w.action, tail).joinToString(" ")
}

/** The tool and the arguments of an approval's summary (`approvals.summary`: `<tool>: <JSON>`); null when it is not. */
internal fun summaryCall(summary: String): Pair<String, JsonObject>? {
    val name = summary.substringBefore(": ")
    if (name == summary || name.any(Char::isWhitespace)) return null
    val args = runCatching { uiWire.parseToJsonElement(summary.substringAfter(": ")) }.getOrNull() as? JsonObject
    return args?.let { name to it }
}

/** An approval's summary as a sentence; one that is not a tool and its arguments stays as it is. */
fun summarySentence(summary: String): String =
    summaryCall(summary)?.let { (name, args) -> toolSentence(name, args) } ?: summary

/**
 * An approval's summary for a notification: the sentence, then every argument on its own line. A notification can hold
 * Approve, so what the sentence cuts or leaves out must be there too.
 */
fun summaryText(summary: String): String {
    val (name, args) = summaryCall(summary) ?: return summary
    val (lines, body) = requestLines(args)
    return (listOf(toolSentence(name, args)) + lines.map { (k, v) -> "$k: ${oneLine(v)}" } + listOfNotNull(body))
        .joinToString("\n")
}
