package com.aston4215.clark.ui

import com.sun.net.httpserver.HttpServer
import java.net.InetSocketAddress
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNotNull
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking
import kotlinx.serialization.json.JsonPrimitive

class PairingTest {
    @Test
    fun onlyASecureAddressOfANamedHostIsTaken() {
        for (good in
            listOf(
                "clark-api.example.com",
                " WSS://Clark-API.example.com/devices ",
                "https://clark-api.example.com/ui/pair#482913",
            )) assertEquals("clark-api.example.com", mainHost(good), good)
        assertEquals("clark.example.com:8443", mainHost("wss://clark.example.com:8443/devices"))
        for (bad in
            listOf(
                "",
                "ws://clark.example.com/devices",
                "http://clark.example.com",
                "clark://clark.example.com",
                "https://user@clark.example.com",
                "https://clark.example.com@evil.example",
                "https://clark.example.com\\@evil.example",
                "192.168.0.4",
                "wss://[::1]/devices",
                "localhost",
                "clark..example.com",
                "clark.example.com:port",
                "clärk.example.com",
                "a b.example.com",
            )) assertNull(mainHost(bad), bad)
    }

    @Test
    fun theTenCharactersOfAnAddressAreKept() {
        val address = "clark.example.com/abcdefghij"
        for (text in listOf(address, "https://$address", "wss://$address/devices", "https://$address/ui/pair#123456")) {
            assertEquals(address, mainHost(text), text)
        }
        // a mistyped one must not lead to whoever answers at the bare host
        for (bad in
            listOf(
                "clark.example.com/abcdefghi",
                "clark.example.com/abcdefgh10",
                "clark.example.com/other/ui",
            )) assertNull(mainHost(bad), bad)
    }

    @Test
    fun theRetiredAddressIsReadAsTheNewOne() {
        assertEquals("clark.aston4215.com", API_HOST)
        for (old in listOf("clark-api.aston4215.com", "wss://clark-api.aston4215.com/devices")) assertEquals(
            API_HOST,
            mainHost(old),
        )
        assertEquals("clark-api.aston4215.com.example.org", mainHost("clark-api.aston4215.com.example.org"))
    }

    @Test
    fun theLookupSendsTheCodeAsAHeaderAndSaysWhatWentWrong() = runBlocking {
        var status = 200
        var body = """{"host": "clark.example.org"}"""
        val seen = mutableListOf<Pair<String, String?>>()
        val server = HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0)
        server.createContext("/") { x ->
            seen += x.requestURI.toString() to x.requestHeaders.getFirst("Clark-Pairing-Code")
            if (status == 302) x.responseHeaders.add("Location", "/elsewhere")
            x.sendResponseHeaders(status, body.length.toLong())
            x.responseBody.use { it.write(body.toByteArray()) }
        }
        server.start()
        try {
            suspend fun ask(code: String = "482913") =
                lookUp("http://127.0.0.1:${server.address.port}", "main.example.org", code)
            assertEquals("clark.example.org", ask().host)
            assertEquals(listOf<Pair<String, String?>>("/ui/pair/find" to "482913"), seen)
            assertTrue(ask("٤٨٢٩١٣").wrongCode) // never sent
            assertEquals(1, seen.size)
            body = """{"host": "http://evil.example"}"""
            assertNull(ask().host)
            status = 302
            assertNull(ask().host)
            assertEquals(3, seen.size) // the redirect was not followed
            status = 404
            body = """{"error": "unknown_code"}"""
            assertTrue(ask().wrongCode)
            body = "Not found\n" // a Clark from before pairing codes
            ask().let { assertTrue("Update Clark" in it.problem.orEmpty() && !it.wrongCode) }
            status = 429
            body = """{"error": "too_many"}"""
            assertTrue("10 minutes" in ask().problem.orEmpty())
            status = 530
            body = "error code: 1033"
            assertTrue("did not answer" in ask().problem.orEmpty())
        } finally {
            server.stop(0)
        }
    }

    @Test
    fun aCodeIsShownOnlyWhereItCanBeLookedUp() {
        fun pair(host: String) = args("code" to "482913", "host" to host)
        assertEquals("Pairing code" to "482 913", typedPairing(pair(API_HOST)))
        assertEquals("Address" to "clark.example.com/abcdefghij", typedPairing(pair("clark.example.com/abcdefghij")))
        assertEquals("Pairing code" to "482 913", typedPairing(args("code" to "482913"))) // tells no host
        assertEquals("Open Clark and enter the pairing code.", NewDevice.Computer.stepsFor(pair(API_HOST))[1])
        assertEquals(
            "Open Clark and enter the address under Advanced.",
            NewDevice.Computer.stepsFor(pair("clark.example.com/abcdefghij"))[1],
        )
    }

    @Test
    fun aDeviceThatWasOnlineBeforeIsNotTheNewOne() {
        fun device(id: String, on: Boolean) = args("id" to id, "connected" to JsonPrimitive(on))
        val before = setOf<String?>("pc")
        assertNull(arrived(listOf(device("pc", true), device("phone", false)), before))
        assertEquals("phone", arrived(listOf(device("pc", true), device("phone", true)), before)?.str("id"))
    }

    /** ISO/IEC 18004's worked example ("01234567" at 1-M) and its table of format bits. */
    @Test
    fun theQrCodesCheckAndFormatBitsAreTheStandards() {
        val data = intArrayOf(0x10, 0x20, 0x0C, 0x56, 0x61, 0x80) + IntArray(10) { if (it % 2 == 0) 0xEC else 0x11 }
        assertEquals(
            listOf(0xA5, 0x24, 0xD4, 0xC1, 0xED, 0x36, 0xC7, 0x87, 0x2C, 0x55),
            qrCheck(data, 10).toList(),
        )
        assertEquals("111011111000100", qrFormat(0).toString(2))
        assertEquals("110011000101111", qrFormat(4).toString(2))
        assertEquals("110100101110110", qrFormat(7).toString(2))
    }

    @Test
    fun theQrCodeHoldsItsText() {
        for (text in
            listOf(
                "a",
                "https://clark.aston4215.com/ui/pair#482913",
                "https://" + "x".repeat(60) + ".example.org/ui/pair#000000",
                "z".repeat(106),
            )) assertEquals(text, read(assertNotNull(qrCode(text))))
        assertNull(qrCode("z".repeat(107)))
    }

    /**
     * Reads a code back by the standard's description, written apart from the encoder: the mask from the format bits,
     * then the modules from the bottom right.
     */
    private fun read(m: Array<BooleanArray>): String {
        val n = m.size
        val format = (0..5).map { m[8][it] } + m[8][7] + m[8][8] + m[7][8] + (5 downTo 0).map { m[it][8] }
        val plain = format.fold(0) { v, b -> v * 2 + if (b) 1 else 0 } xor 0b101010000010010
        assertEquals(0b01, plain shr 13, "level L")
        val mask = plain shr 10 and 7
        fun fixed(r: Int, c: Int) =
            r == 6 ||
                c == 6 ||
                r < 9 && c < 9 ||
                r < 9 && c >= n - 8 ||
                r >= n - 8 && c < 9 ||
                n > 21 && r in n - 9..n - 5 && c in n - 9..n - 5
        fun flips(r: Int, c: Int) =
            when (mask) {
                0 -> (r + c) % 2 == 0
                1 -> r % 2 == 0
                2 -> c % 3 == 0
                3 -> (r + c) % 3 == 0
                4 -> (r / 2 + c / 3) % 2 == 0
                5 -> r * c % 2 + r * c % 3 == 0
                6 -> (r * c % 2 + r * c % 3) % 2 == 0
                else -> ((r + c) % 2 + r * c % 3) % 2 == 0
            }
        val columns = ((n - 1 downTo 8 step 2) + listOf(5, 3, 1)).withIndex()
        val bits = columns.flatMap { (i, c) ->
            (if (i % 2 == 0) (n - 1 downTo 0) else (0 until n)).flatMap { r ->
                listOf(c, c - 1).filter { !fixed(r, it) }.map { m[r][it] != flips(r, it) }
            }
        }
        fun number(at: Int, size: Int) = bits.subList(at, at + size).fold(0) { v, b -> v * 2 + if (b) 1 else 0 }
        assertEquals(4, number(0, 4), "byte mode")
        return ByteArray(number(4, 8)) { number(12 + it * 8, 8).toByte() }.decodeToString()
    }

    @Test
    fun anotherHostIsUsedOnlyOnceTheOwnerConfirmedIt() {
        val form = PairForm("evil.example.org", "482913", saved = "mine.example.org")
        assertNull(form.typed()) // the link's own host, prefilled
        assertEquals("evil.example.org" to null, form.ask to form.problem)
        form.ask = null
        for (known in listOf(API_HOST, "mine.example.org")) {
            form.address = "wss://$known/devices"
            assertEquals(known, form.typed())
            assertNull(form.ask)
        }
    }
}
