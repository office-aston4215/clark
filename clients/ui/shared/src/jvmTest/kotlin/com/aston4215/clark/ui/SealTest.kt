package com.aston4215.clark.ui

import java.io.File
import java.util.Base64
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFails
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

/** The Python seal's vectors (contracts/ui/seal.json): the same bytes both ways. */
class SealTest {
    private val v =
        Json.parseToJsonElement(File(System.getProperty("clark.uiSamples")).resolveSibling("seal.json").readText())
            .jsonObject

    private fun s(key: String) = v.getValue(key).toString().trim('"')

    private fun bytes(key: String) = Base64.getDecoder().decode(s(key))

    @Test
    fun sealsAsPythonDoes() {
        assertEquals(
            s("recipient_public"),
            Base64.getEncoder().encodeToString(Seal.publicOf(bytes("recipient_private"))),
        )
        assertEquals(
            s("sealed"),
            Seal.seal(s("recipient_public"), s("text"), bytes("ephemeral_private"), bytes("nonce")),
        )
    }

    @Test
    fun opensWhatPythonSealedAndNothingElse() {
        assertEquals(s("text"), Seal.unseal(bytes("recipient_private"), s("sealed")))
        assertFails { Seal.unseal(ByteArray(32) { 7 }, s("sealed")) }
        val (private, public) = Seal.newKey()
        assertEquals("x", Seal.unseal(private, Seal.seal(public, "x")))
    }
}
