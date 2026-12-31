package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import kotlinx.coroutines.Job
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// The lists that only grow, read a page at a time.

/** More than a page is new since the last read: what lies between the newest page and the rows shown was never read. */
internal fun gapBehind(page: List<JsonObject>, had: List<JsonObject>): Boolean {
    val ids = had.map { it.str("id") }.toSet()
    return page.size >= Pages.PAGE && page.none { it.str("id") in ids }
}

/** The first page read again, over the rows shown; after a gap only the page stays, and "Older" reads on from it. */
internal fun newestFirst(page: List<JsonObject>, had: List<JsonObject>): List<JsonObject> {
    if (gapBehind(page, had)) return page
    val ids = page.map { it.str("id") }.toSet()
    return page + had.filter { it.str("id") !in ids }
}

/**
 * One read at a time: ui-api answers calls side by side, so an older answer could land last. A read asked for meanwhile
 * runs once the one on its way ends; a refusal asks for nothing more by itself.
 */
internal class OneRead {
    var busy by mutableStateOf(false)
        private set

    private var next: (() -> Job)? = null

    operator fun invoke(read: () -> Job) {
        if (busy) {
            next = read
            return
        }
        busy = true
        read().invokeOnCompletion {
            busy = false
            next?.let {
                next = null
                invoke(it)
            }
        }
    }
}

/** One list read a page at a time with `before` (the oldest row's [at]); [first] is the first page's whole answer. */
class Pages(
    private val ops: OpRunner,
    private val op: String,
    private val base: JsonObject,
    private val key: String,
    private val at: String,
) {
    var rows by mutableStateOf<List<JsonObject>>(emptyList())
    var first by mutableStateOf<JsonObject?>(null)
    var more by mutableStateOf(false)
    private val reads = OneRead()
    /** A page is on its way: a second click does not ask for the same page again. */
    val loading
        get() = reads.busy

    /** The first page was refused (the problem is on the ops' line): offer Try again instead of a skeleton forever. */
    var failed by mutableStateOf(false)
        private set

    fun load() {
        if (!loading) reads(::older)
    }

    /** The newest page again; the older ones stay. After a read in flight, which may have missed the change. */
    fun refresh() = reads { if (first == null) older() else newest() }

    private fun older(): Job {
        failed = false
        return ops.run(
                op,
                JsonObject(
                    base + (rows.lastOrNull()?.str(at)?.let { mapOf("before" to JsonPrimitive(it)) } ?: emptyMap())
                ),
            ) { data ->
                if (first == null) first = data
                val page = data.rows(key)
                rows = rows + page
                more = page.size >= PAGE
            }
            .also { it.invokeOnCompletion { failed = first == null } }
    }

    private fun newest() =
        ops.run(op, base) { data ->
            val page = data.rows(key)
            first = data
            if (gapBehind(page, rows)) more = true
            rows = newestFirst(page, rows)
        }

    companion object {
        const val PAGE = 50
    }
}

@Composable
internal fun rememberPages(
    ops: OpRunner,
    op: String,
    base: JsonObject,
    key: String,
    stamp: Any,
    at: String = "created_at",
): Pages {
    val pages = remember(op, base) { Pages(ops, op, base, key, at) }
    LaunchedEffect(pages, stamp) { pages.refresh() }
    return pages
}

@Composable
internal fun Older(pages: Pages) {
    if (pages.more) Box(Modifier.padding(top = Space.s10)) { Btn("Older", { pages.load() }, enabled = !pages.loading) }
}

/** A tab's first read: the skeleton while it comes, Try again when it was refused. */
@Composable
internal fun FirstPage(
    failed: Boolean,
    problem: String?,
    what: String,
    retry: () -> Unit,
    skeleton: @Composable Bones.() -> Unit,
) {
    if (failed) LoadProblem(what, problem.orEmpty(), retry = retry) else rememberBones().skeleton()
}
