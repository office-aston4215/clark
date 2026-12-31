package com.aston4215.clark.files

import com.aston4215.clark.FileRequest
import java.io.File
import java.nio.file.Files
import java.nio.file.Path
import java.security.MessageDigest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.boolean
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.int
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** contracts/device/file_cases.json, which test_files.py reads too, and the operations' result data. */
class PhoneFilesTest {
    private val cases =
        Json.parseToJsonElement(
                File(System.getProperty("clark.samples") ?: error("clark.samples is not set"))
                    .resolveSibling("file_cases.json")
                    .readText()
            )
            .jsonObject

    private fun tree(roots: List<String>): Path =
        Files.createTempDirectory("clark-files").also { base ->
            roots.forEach { Files.createDirectories(base.resolve(it)) }
        }

    private fun strings(c: JsonObject, key: String) = c.getValue(key).jsonArray.map { it.jsonPrimitive.content }

    private fun sha256(text: String) =
        MessageDigest.getInstance("SHA-256").digest(text.toByteArray()).joinToString("") { "%02x".format(it) }

    private fun ask(op: String, roots: List<String>, vararg args: Pair<String, Any>) =
        PhoneFiles.answer(
            1,
            FileRequest(
                "00000000-0000-4000-8000-000000000001",
                op,
                buildJsonObject { for ((k, v) in args) if (v is Boolean) put(k, v) else put(k, v.toString()) },
                roots,
            ),
            true,
        )

    @Test fun thePageSizeIsPythons() = assertEquals(cases.getValue("page").jsonPrimitive.int, FILE_READ_PAGE)

    @Test
    fun insideCasesMatchPython() {
        for (case in cases.getValue("inside").jsonArray) {
            val c = case.jsonObject
            val base = tree(strings(c, "roots"))
            val ok = runCatching {
                PhoneFiles.inside(
                    base.resolve(c.getValue("path").jsonPrimitive.content).toString(),
                    strings(c, "roots").map { base.resolve(it).toString() },
                )
            }
                .isSuccess
            assertEquals(c.getValue("name").jsonPrimitive.content, c.getValue("ok").jsonPrimitive.boolean, ok)
        }
    }

    @Test
    fun deleteCasesMatchPython() {
        for (case in cases.getValue("delete").jsonArray) {
            val c = case.jsonObject
            val base = tree(strings(c, "roots"))
            val roots = strings(c, "roots").map { base.resolve(it).toString() }
            val p = PhoneFiles.inside(base.resolve(c.getValue("path").jsonPrimitive.content).toString(), roots)
            assertEquals(
                c.getValue("name").jsonPrimitive.content,
                c.getValue("ok").jsonPrimitive.boolean,
                !PhoneFiles.isRoot(p, roots) && !PhoneFiles.holdsRoot(p, roots),
            )
        }
    }

    @Test
    fun globCasesMatchPython() {
        for (case in cases.getValue("glob").jsonArray) {
            val c = case.jsonObject
            val glob = c.getValue("glob").jsonPrimitive.content
            val name = c.getValue("name").jsonPrimitive.content
            assertEquals("$glob $name", c.getValue("match").jsonPrimitive.boolean, PhoneFiles.globMatcher(glob)(name))
        }
    }

    @Test
    fun writeReplacesOnlyWithTheCurrentSha256AndReadGivesIt() {
        val base = tree(listOf("r"))
        val roots = listOf(base.resolve("r").toString())
        val f = base.resolve("r/d/n.txt").toString()
        assertTrue(ask("write", roots, "path" to f, "content" to "one").ok)
        assertEquals("exists", ask("write", roots, "path" to f, "content" to "two").code)
        assertEquals(
            "changed",
            ask("write", roots, "path" to f, "content" to "two", "expected_sha256" to "0".repeat(64)).code,
        )
        val read = ask("read", roots, "path" to f).data!!
        assertEquals(sha256("one"), read.getValue("sha256").jsonPrimitive.content)
        assertTrue(ask("write", roots, "path" to f, "content" to "two", "expected_sha256" to sha256("one")).ok)
        assertEquals(listOf("n.txt"), File(f).parentFile!!.list()!!.toList()) // no temp file is left beside it
        assertEquals("two", File(f).readText())
        assertTrue(ask("write", roots, "path" to f, "content" to "!", "append" to true).ok)
        assertEquals("two!", File(f).readText())
    }

    @Test
    fun copyNeverOverwritesAndSearchFindsNamesBelow() {
        val base = tree(listOf("r/sub"))
        val roots = listOf(base.resolve("r").toString())
        File(base.resolve("r/A.TXT").toString()).writeText("a")
        File(base.resolve("r/sub/b.txt").toString()).writeText("b")
        val src = base.resolve("r/A.TXT").toString()
        assertTrue(ask("copy", roots, "src" to src, "dst" to base.resolve("r/c.txt").toString()).ok)
        assertEquals("exists", ask("copy", roots, "src" to src, "dst" to base.resolve("r/c.txt").toString()).code)
        val found = ask("search", roots, "path" to roots[0], "glob" to "*.txt").data!!.getValue("matches").jsonArray
        assertEquals(3, found.size)
        assertTrue(ask("mkdir", roots, "path" to base.resolve("r/x/y").toString()).ok)
        val entries = ask("list", roots, "path" to roots[0]).data!!.getValue("entries").jsonArray
        assertEquals(
            listOf("A.TXT", "c.txt", "sub", "x"),
            entries.map { it.jsonObject.getValue("name").jsonPrimitive.content },
        )
    }

    @Test
    fun readHashesTheBytesTheTextCameFromAndOnlyForAWholeFile() {
        val base = tree(listOf("r"))
        val roots = listOf(base.resolve("r").toString())
        val f = base.resolve("r/big.txt")
        Files.writeString(f, "x".repeat(FILE_READ_PAGE + 5))
        val first = ask("read", roots, "path" to f.toString()).data!!
        assertEquals(FILE_READ_PAGE, first.getValue("next").jsonPrimitive.int)
        assertTrue(first.getValue("sha256") is kotlinx.serialization.json.JsonNull)
        val rest = ask("read", roots, "path" to f.toString(), "offset" to FILE_READ_PAGE).data!!
        assertTrue(rest.getValue("sha256") is kotlinx.serialization.json.JsonNull) // a page of a file is not the whole
        Files.writeString(f, "short")
        assertEquals(
            sha256("short"),
            ask("read", roots, "path" to f.toString()).data!!.getValue("sha256").jsonPrimitive.content,
        )
    }

    @Test
    fun aStarHeavyGlobFinishesAndAReversedRangeMatchesNothing() {
        val start = System.nanoTime()
        assertFalse(PhoneFiles.globMatcher("*a*a*a*a*a*a*a*a*a*a*a*a*b")("a".repeat(40)))
        assertTrue((System.nanoTime() - start) < 1_000_000_000L)
        assertFalse(PhoneFiles.globMatcher("[z-a]")("a"))
    }

    @Test
    fun aNonTextShaOrAMissingDeleteIsAnAnswer() {
        val base = tree(listOf("r"))
        val roots = listOf(base.resolve("r").toString())
        val f = base.resolve("r/a.txt").toString()
        File(f).writeText("a")
        val bad = badShaArgs(f)
        assertEquals(
            "invalid_arguments",
            PhoneFiles.answer(1, FileRequest("00000000-0000-4000-8000-000000000001", "write", bad, roots), true).code,
        )
        val gone = ask("delete", roots, "path" to base.resolve("r/none").toString())
        assertEquals("os_error", gone.code)
        assertTrue(gone.data!!.getValue("error").jsonPrimitive.content.contains("does not exist"))
    }

    private fun badShaArgs(f: String) = buildJsonObject {
        put("path", f)
        put("content", "b")
        put("expected_sha256", 5)
    }

    @Test
    fun deleteIsPermanentAndKeepsTheRoots() {
        val base = tree(listOf("r/d/e"))
        val roots = listOf(base.resolve("r").toString())
        val gone = ask("delete", roots, "path" to base.resolve("r/d").toString())
        assertEquals("permanent", gone.data!!.getValue("outcome").jsonPrimitive.content)
        assertFalse(Files.exists(base.resolve("r/d")))
        assertEquals("path_refused", ask("delete", roots, "path" to roots[0]).code)
        assertTrue(Files.exists(base.resolve("r")))
    }

    @Test
    fun refusalsAreResults() {
        val base = tree(listOf("r"))
        val roots = listOf(base.resolve("r").toString())
        assertEquals("invalid_arguments", ask("read", roots).code)
        assertEquals("path_refused", ask("read", roots, "path" to base.resolve("x").toString()).code)
        File(base.resolve("r/f.txt").toString()).writeText("f")
        assertEquals("exists", ask("mkdir", roots, "path" to base.resolve("r/f.txt").toString()).code)
        Files.createDirectories(base.resolve("r/d"))
        assertEquals(
            "refused",
            ask("copy", roots, "src" to base.resolve("r/d").toString(), "dst" to base.resolve("r/d/in").toString())
                .code,
        )
        assertEquals("os_error", ask("read", roots, "path" to base.resolve("r/missing").toString()).code)
        val off =
            PhoneFiles.answer(
                3,
                FileRequest(
                    "00000000-0000-4000-8000-000000000001",
                    "read",
                    JsonObject(mapOf("path" to JsonPrimitive("x"))),
                    roots,
                ),
                false,
            )
        assertEquals(listOf<Any?>(3, false, "no_access"), listOf(off.seq, off.ok, off.code))
    }
}
