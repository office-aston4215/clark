package com.aston4215.clark.files

import com.aston4215.clark.FileRequest
import com.aston4215.clark.FileResult
import java.io.IOException
import java.io.InputStream
import java.io.InputStreamReader
import java.io.UncheckedIOException
import java.nio.ByteBuffer
import java.nio.channels.Channels
import java.nio.channels.FileChannel
import java.nio.file.FileAlreadyExistsException
import java.nio.file.Files
import java.nio.file.InvalidPathException
import java.nio.file.LinkOption.NOFOLLOW_LINKS
import java.nio.file.Path
import java.nio.file.Paths
import java.nio.file.StandardCopyOption
import java.nio.file.StandardOpenOption.APPEND
import java.nio.file.StandardOpenOption.CREATE
import java.nio.file.StandardOpenOption.CREATE_NEW
import java.nio.file.StandardOpenOption.READ
import java.nio.file.StandardOpenOption.WRITE
import java.nio.file.attribute.BasicFileAttributes
import java.security.DigestInputStream
import java.security.MessageDigest
import java.time.temporal.ChronoUnit
import java.util.Locale
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.add
import kotlinx.serialization.json.booleanOrNull
import kotlinx.serialization.json.buildJsonArray
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.contentOrNull
import kotlinx.serialization.json.put

/** Characters per read page: files.py FILE_READ_PAGE (contracts/device/file_cases.json `page`). */
const val FILE_READ_PAGE = 100_000

/** An operation refused before it changed anything; `code` is the result's code, as files.py `Refused`. */
class Refused(val code: String, message: String) : Exception(message)

/**
 * The file tools on the phone (D-EU): the operations of shared/src/clark/common/files.py with the same result data,
 * confined to the request's roots. A path is resolved first (`..`, then every link through `toRealPath`), then must lie
 * inside a root, compared per component on case-folded names (shared storage looks names up without case). `/sdcard` is
 * `/storage/emulated/0`. A phone has no Recycle Bin: every delete is permanent, and an allowed root or a folder holding
 * one is never deleted or moved (D-DQ). contracts/device/file_cases.json holds the cases both sides pass.
 */
object PhoneFiles {
    fun answer(seq: Int, request: FileRequest, granted: Boolean): FileResult {
        fun failed(code: String, text: String) =
            FileResult(
                seq = seq,
                request = request.request,
                ok = false,
                data = buildJsonObject { put("error", text) },
                code = code,
            )
        if (!granted) return failed("no_access", "All files access is off on this phone.")
        return try {
            FileResult(
                seq = seq,
                request = request.request,
                ok = true,
                data = run(request.op, request.args, request.roots),
                code = null,
            )
        } catch (e: Refused) {
            failed(e.code, e.message ?: e.code)
        } catch (e: UncheckedIOException) {
            failed("os_error", "${e.cause?.let { it::class.simpleName }}: ${e.message}")
        } catch (e: Exception) { // an answer is always data: nothing unforeseen may end the app
            failed("os_error", "${e::class.simpleName}: ${e.message}")
        }
    }

    fun run(op: String, a: JsonObject, roots: List<String>): JsonObject =
        when (op) {
            "read" -> read(inside(a.str("path"), roots), offset(a))
            "write" -> write(inside(a.str("path"), roots), a)
            "list" ->
                list(
                    inside(a.str("path"), roots),
                    (a["glob"] as? JsonPrimitive)?.contentOrNull?.ifEmpty { null } ?: "*",
                )
            "search" -> search(inside(a.str("path"), roots), a.str("glob"))
            "copy" -> copy(inside(a.str("src"), roots), inside(a.str("dst"), roots))
            "move" -> move(inside(a.str("src"), roots), inside(a.str("dst"), roots), roots)
            "mkdir" -> mkdir(inside(a.str("path"), roots))
            "delete" -> delete(inside(a.str("path"), roots), roots)
            else -> throw Refused("invalid_arguments", "Unknown operation $op.")
        }

    // ---- confinement ----

    private fun fold(s: String) = s.lowercase(Locale.ROOT)

    private fun alias(path: String) =
        if (path == "/sdcard" || path.startsWith("/sdcard/")) "/storage/emulated/0" + path.removePrefix("/sdcard")
        else path

    /**
     * `path` with `..` and every link resolved: the deepest part that exists through `toRealPath`, the rest as written.
     */
    private fun resolve(path: String): Path {
        val p =
            try {
                Paths.get(alias(path))
            } catch (_: InvalidPathException) {
                throw Refused("path_refused", "$path is not a path")
            }
        if (!p.isAbsolute) throw Refused("path_refused", "$path is not an absolute path")
        var head: Path? = p.normalize()
        val tail = ArrayDeque<String>()
        while (head != null && !Files.exists(head, NOFOLLOW_LINKS)) {
            head.fileName?.let { tail.addFirst(it.toString()) }
            head = head.parent
        }
        var out =
            try {
                head?.toRealPath() ?: p.root
            } catch (_: IOException) {
                throw Refused("path_refused", "$path leads through a broken link")
            }
        for (name in tail) out = out.resolve(name)
        return out
    }

    private fun key(p: Path) = listOf(fold(p.root?.toString() ?: "")) + p.map { fold(it.toString()) }

    private fun under(p: Path, root: Path): Boolean {
        val (a, b) = key(p) to key(root)
        return a.size >= b.size && a.subList(0, b.size) == b
    }

    private fun same(a: Path, b: Path) = key(a) == key(b)

    fun inside(path: String, roots: List<String>): Path {
        val r = resolve(path)
        if (roots.any { root -> runCatching { under(r, resolve(root)) }.getOrDefault(false) }) return r
        throw Refused("path_refused", "$path is outside permissions.device_paths")
    }

    fun isRoot(p: Path, roots: List<String>) = p.parent == null || roots.any { same(p, resolve(it)) }

    fun holdsRoot(p: Path, roots: List<String>) = roots.any {
        val r = resolve(it)
        !same(r, p) && under(r, p)
    }

    private sealed interface Tok

    private object Star : Tok

    private object AnyOne : Tok

    private class Lit(val c: Int) : Tok

    private class Cls(val negate: Boolean, val ranges: List<IntRange>) :
        Tok // a reversed range is empty: it matches nothing

    /**
     * fnmatch on case-folded names: `*` any run, `?` one character, `[seq]` and `[!seq]` one of (or none of) them. The
     * glob is prepared once; the match is a two-pointer walk (no backtracking blow-up, however many `*`).
     */
    fun globMatcher(glob: String): (String) -> Boolean {
        val g = fold(glob).codePoints().toArray()
        val toks = ArrayList<Tok>()
        var i = 0
        while (i < g.size) {
            val c = g[i++]
            var end = -1
            if (c == '['.code) {
                val neg = g.getOrNull(i) == '!'.code
                end = (i + (if (neg) 2 else 1)..<g.size).firstOrNull { g[it] == ']'.code } ?: -1
            }
            when {
                c == '*'.code -> if (toks.lastOrNull() !== Star) toks.add(Star)
                c == '?'.code -> toks.add(AnyOne)
                end > 0 -> {
                    toks.add(set(g.copyOfRange(i, end)))
                    i = end + 1
                }
                else -> toks.add(Lit(c))
            }
        }
        return { name -> matches(toks, fold(name).codePoints().toArray()) }
    }

    /**
     * One `[...]` as CPython's fnmatch.translate reads it: the text is cut at its hyphens into chunks, a reversed range
     * (`z-a`) is dropped by merging the chunks around it, and only then is the result read: `!` first negates, nothing
     * left matches nothing, a lone `!` matches any one character (so `[b-a!]` is any, `[b-a!c]` is `[!c]`).
     */
    private fun set(s: IntArray): Tok {
        val dash = '-'.code
        val chunks = ArrayList<List<Int>>()
        if (dash !in s) chunks.add(s.toList())
        else {
            var i = 0
            var k = if (s[0] == '!'.code) 2 else 1
            while (true) {
                k = (k..<s.size).firstOrNull { s[it] == dash } ?: break
                chunks.add(s.slice(i..<k).toList())
                i = k + 1
                k += 3
            }
            if (i < s.size) chunks.add(s.slice(i..<s.size).toList()) else chunks[chunks.size - 1] = chunks.last() + dash
            for (j in chunks.size - 1 downTo 1) {
                if (chunks[j - 1].isNotEmpty() && chunks[j].isNotEmpty() && chunks[j - 1].last() > chunks[j][0]) {
                    chunks[j - 1] = chunks[j - 1].dropLast(1) + chunks[j].drop(1)
                    chunks.removeAt(j)
                }
            }
        }
        if (chunks.all { it.isEmpty() }) return Cls(false, emptyList())
        if (chunks.size == 1 && chunks[0] == listOf('!'.code)) return AnyOne
        // the chunks joined by a hyphen (-1 here) are what the regex reads: a hyphen first in the set is a letter, else
        // it makes a range
        val flat = ArrayList<Int>()
        for ((j, c) in chunks.withIndex()) {
            if (j > 0) flat.add(-1)
            flat.addAll(c)
        }
        val neg = flat[0] == '!'.code
        val ranges = ArrayList<IntRange>()
        var k = if (neg) 1 else 0
        while (k < flat.size) {
            val x = if (flat[k] == -1) dash else flat[k]
            if (flat[k] != -1 && k + 2 < flat.size && flat[k + 1] == -1 && flat[k + 2] != -1) {
                ranges.add(x..flat[k + 2])
                k += 3
            } else {
                ranges.add(x..x)
                k++
            }
        }
        return Cls(neg, ranges)
    }

    private fun matches(toks: List<Tok>, s: IntArray): Boolean {
        var t = 0
        var n = 0
        var starT = -1
        var starN = 0
        while (n < s.size) {
            val tk = toks.getOrNull(t)
            val hit =
                when (tk) {
                    is Lit -> tk.c == s[n]
                    is Cls -> tk.ranges.any { s[n] in it } != tk.negate
                    AnyOne -> true
                    else -> false
                }
            when {
                tk === Star -> {
                    starT = t++
                    starN = n
                }
                hit -> {
                    t++
                    n++
                }
                starT >= 0 -> {
                    t = starT + 1
                    n = ++starN
                }
                else -> return false
            }
        }
        while (toks.getOrNull(t) === Star) t++
        return t == toks.size
    }

    // ---- operations ----

    private fun JsonObject.str(key: String): String =
        (this[key] as? JsonPrimitive)?.takeIf { it.isString }?.content
            ?: throw Refused("invalid_arguments", "Missing argument '$key'.")

    private fun offset(a: JsonObject): Int {
        val v = a["offset"]
        if (v == null || v is JsonNull) return 0
        val n =
            (v as? JsonPrimitive)?.content?.toIntOrNull()
                ?: throw Refused("invalid_arguments", "offset must be a whole number")
        if (n < 0) throw Refused("invalid_arguments", "offset cannot be negative")
        return n
    }

    /** Hashes what is left of `s`; the caller closes it. */
    private fun sha256(s: InputStream): String {
        val digest = MessageDigest.getInstance("SHA-256")
        val buf = ByteArray(1 shl 16)
        while (true) {
            val n = s.read(buf)
            if (n < 0) break
            digest.update(buf, 0, n)
        }
        return digest.hex()
    }

    private fun MessageDigest.hex() = digest().joinToString("") { "%02x".format(it) }

    private fun sha256(p: Path): String = Files.newInputStream(p).use(::sha256)

    /**
     * Up to FILE_READ_PAGE characters (code points, as Python counts them) from `offset`, the next offset, and, when
     * this read took the whole file (offset 0, end reached), the sha256 of the very bytes the text came from.
     */
    private fun page(p: Path, offset: Int): Triple<String, Int?, String?> {
        val digest = MessageDigest.getInstance("SHA-256")
        DigestInputStream(Files.newInputStream(p), digest).use { raw ->
            val r = InputStreamReader(raw, Charsets.UTF_8).buffered()
            fun whole() = if (offset == 0) digest.hex() else null
            var skipped = 0
            while (skipped < offset) {
                val c = r.read()
                if (c < 0) return Triple("", null, null)
                if (!Character.isHighSurrogate(c.toChar())) skipped++
            }
            val out = StringBuilder()
            var n = 0
            while (n < FILE_READ_PAGE) {
                val c = r.read()
                if (c < 0) return Triple(out.toString(), null, whole())
                out.append(c.toChar())
                if (!Character.isHighSurrogate(c.toChar())) n++
            }
            return if (r.read() < 0) Triple(out.toString(), null, whole()) else Triple(out.toString(), offset + n, null)
        }
    }

    private fun read(p: Path, offset: Int): JsonObject {
        val (text, next, sha) = page(p, offset)
        return buildJsonObject {
            put("text", text)
            put("next", next)
            put("sha256", sha)
        }
    }

    private fun write(p: Path, a: JsonObject): JsonObject {
        val content = a.str("content")
        val append = (a["append"] as? JsonPrimitive)?.booleanOrNull == true
        val expected =
            a["expected_sha256"]
                ?.takeIf { it !is JsonNull }
                ?.let {
                    (it as? JsonPrimitive)?.takeIf { v -> v.isString }?.content
                        ?: throw Refused("invalid_arguments", "expected_sha256 must be text")
                }
        val data = content.toByteArray(Charsets.UTF_8) // first: nothing is touched before the content is ready
        if (expected != null) {
            if (!Files.exists(p, NOFOLLOW_LINKS)) throw Refused("changed", "$p no longer exists.")
            if (append) {
                FileChannel.open(p, READ, WRITE).use { ch -> // one open: no gap between the check and the write
                    if (sha256(Channels.newInputStream(ch)) != expected.lowercase())
                        throw Refused("changed", "$p changed since it was read (its sha256 differs); read it again.")
                    ch.position(ch.size())
                    ByteBuffer.wrap(data).let { while (it.hasRemaining()) ch.write(it) }
                }
            } else {
                // a replace is written whole beside the file, then renamed over it: a failed write leaves the old file.
                // The check
                // reads the file just before the rename, so its window is no wider than the open-then-write one was.
                // Accepted: the rename gives the file a new identity (new inode: hard links and the owner's extra
                // attributes are not
                // kept) and needs the right to create files in the folder.
                val tmp = Files.createTempFile(p.parent, ".clark-", ".tmp")
                try {
                    Files.write(tmp, data)
                    if (sha256(p) != expected.lowercase())
                        throw Refused("changed", "$p changed since it was read (its sha256 differs); read it again.")
                    Files.move(tmp, p, StandardCopyOption.REPLACE_EXISTING, StandardCopyOption.ATOMIC_MOVE)
                } finally {
                    Files.deleteIfExists(tmp)
                }
            }
        } else {
            Files.createDirectories(p.parent)
            try {
                Files.write(p, data, *(if (append) arrayOf(CREATE, APPEND) else arrayOf(CREATE_NEW, WRITE)))
            } catch (_: FileAlreadyExistsException) {
                throw Refused("exists", "$p already exists; give expected_sha256 from file_read to replace it.")
            }
        }
        return buildJsonObject {
            put("path", p.toString())
            put("chars", content.codePointCount(0, content.length))
            put("sha256", sha256(p))
        }
    }

    private fun mkdir(p: Path): JsonObject {
        if (Files.exists(p) && !Files.isDirectory(p)) throw Refused("exists", "$p is a file.")
        Files.createDirectories(p)
        return buildJsonObject { put("path", p.toString()) }
    }

    private fun children(d: Path): List<Path> = Files.list(d).use { s -> s.iterator().asSequence().toList() }

    private fun list(d: Path, glob: String): JsonObject {
        if ('/' in glob || '\\' in glob)
            throw Refused(
                "invalid_arguments",
                "on a phone the glob names entries of this folder only; file_search looks in subfolders",
            )
        val match = globMatcher(glob)
        val entries = children(d).filter { match(it.fileName.toString()) }.sortedBy { it.fileName.toString() }
        return buildJsonObject {
            put(
                "entries",
                buildJsonArray {
                    for (p in entries) {
                        val attrs = Files.readAttributes(p, BasicFileAttributes::class.java, NOFOLLOW_LINKS)
                        add(
                            buildJsonObject {
                                put("name", p.fileName.toString())
                                put("dir", attrs.isDirectory)
                                put("size", if (attrs.isDirectory) null else attrs.size())
                                put(
                                    "modified",
                                    attrs.lastModifiedTime().toInstant().truncatedTo(ChronoUnit.SECONDS).toString(),
                                )
                            }
                        )
                    }
                },
            )
        }
    }

    private fun search(base: Path, glob: String): JsonObject {
        if (glob.isEmpty() || '/' in glob || '\\' in glob)
            throw Refused("invalid_arguments", "the glob names files, without a folder")
        // Files.walk never follows a link, so nothing outside the folder is reached
        val match = globMatcher(glob)
        val hits =
            Files.walk(base).use { s ->
                s.iterator()
                    .asSequence()
                    .filter { it != base && match(it.fileName.toString()) }
                    .map { it.toString() }
                    .toList()
            }
        return buildJsonObject { put("matches", buildJsonArray { hits.sorted().forEach { add(it) } }) }
    }

    private fun noLinks(p: Path, verb: String) {
        if (Files.walk(p).use { s -> s.iterator().asSequence().any { Files.isSymbolicLink(it) } })
            throw Refused("refused", "$p contains a link; it is not $verb.")
    }

    private fun copy(src: Path, dst: Path): JsonObject {
        if (Files.exists(dst, NOFOLLOW_LINKS)) throw Refused("exists", "$dst already exists; nothing was copied.")
        Files.createDirectories(dst.parent)
        if (Files.isDirectory(src, NOFOLLOW_LINKS)) {
            if (under(dst, src)) throw Refused("refused", "$dst is inside $src; a folder is not copied into itself.")
            noLinks(src, "copied")
            // parents come before their children in the walk; listed first, so the copy is not walked
            for (p in Files.walk(src).use { s -> s.iterator().asSequence().toList() }) Files.copy(
                p,
                dst.resolve(src.relativize(p).toString()),
            )
        } else Files.copy(src, dst)
        return buildJsonObject {
            put("src", src.toString())
            put("dst", dst.toString())
        }
    }

    private fun move(src: Path, dst: Path, roots: List<String>): JsonObject {
        if (isRoot(src, roots)) throw Refused("path_refused", "$src is an allowed folder itself and is not moved")
        if (holdsRoot(src, roots)) throw Refused("path_refused", "$src holds an allowed folder and is not moved")
        if (Files.exists(dst, NOFOLLOW_LINKS)) throw Refused("exists", "$dst already exists; nothing was moved.")
        Files.createDirectories(dst.parent)
        Files.move(src, dst)
        return buildJsonObject {
            put("src", src.toString())
            put("dst", dst.toString())
        }
    }

    /** Deletes for good: a folder bottom-up; a link is deleted itself, never followed. */
    private fun remove(p: Path) {
        if (Files.isDirectory(p, NOFOLLOW_LINKS)) children(p).forEach(::remove)
        Files.delete(p)
    }

    private fun delete(p: Path, roots: List<String>): JsonObject {
        if (isRoot(p, roots)) throw Refused("path_refused", "$p is an allowed folder itself and is not deleted")
        if (holdsRoot(p, roots)) throw Refused("path_refused", "$p holds an allowed folder and is not deleted")
        if (!Files.exists(p, NOFOLLOW_LINKS)) throw IOException("$p does not exist.")
        try {
            remove(p)
        } catch (e: IOException) {
            throw IOException("$p could not be deleted (${e::class.simpleName}); it is still there, at least in part.")
        }
        return buildJsonObject {
            put("path", p.toString())
            put("outcome", "permanent")
        }
    }
}
