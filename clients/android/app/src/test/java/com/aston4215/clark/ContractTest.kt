package com.aston4215.clark

import com.aston4215.clark.control.siteAllowed
import java.io.File
import kotlinx.serialization.SerializationException
import kotlinx.serialization.descriptors.elementNames
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Test

/** The samples are exported from the Python models (contracts/device); both sides must read and write them alike. */
class ContractTest {
    private val samples =
        File(System.getProperty("clark.samples") ?: error("system property clark.samples is not set"))
            .listFiles { f -> f.extension == "json" }!!
            .sortedBy { it.name }

    private val linkTypes = LinkMessage.serializer().descriptor.getElementDescriptor(1).elementNames.toSet()
    private val deviceTypes = DeviceMessage.serializer().descriptor.getElementDescriptor(1).elementNames.toSet()

    @Test
    fun everySampleRoundTrips() {
        for (file in samples) {
            val text = file.readText()
            val type = Json.parseToJsonElement(text).jsonObject.getValue("type").jsonPrimitive.content
            val again =
                if (type in linkTypes) {
                    wire.encodeToString(LinkMessage.serializer(), wire.decodeFromString(LinkMessage.serializer(), text))
                } else {
                    wire.encodeToString(
                        DeviceMessage.serializer(),
                        wire.decodeFromString(DeviceMessage.serializer(), text),
                    )
                }
            assertEquals(file.name, Json.parseToJsonElement(text), Json.parseToJsonElement(again))
        }
    }

    @Test
    fun everyMessageHasASample() {
        assertEquals(samples.map { it.nameWithoutExtension }.toSet(), linkTypes + deviceTypes)
    }

    @Test
    fun helloCarriesTheProtocol() {
        val hello =
            wire.decodeFromString(DeviceMessage.serializer(), File(samples[0].parentFile, "hello.json").readText())
                as Hello
        assertEquals(PROTOCOL, hello.protocol)
    }

    @Test
    fun tokensNameWhatTheyAnswer() {
        val answer =
            wire.decodeFromString(LinkMessage.serializer(), File(samples[0].parentFile, "tokens.json").readText())
                as Tokens
        assertEquals(Positions(listOf(0), emptyList()), answer.answers)
        val round = wire.decodeFromString(LinkMessage.serializer(), """{"type":"tokens","stt":[],"tts":[]}""") as Tokens
        assertEquals(null, round.answers) // a full round
    }

    @Test
    fun anAzureTokenCarriesItsRegion() {
        val answer =
            wire.decodeFromString(LinkMessage.serializer(), File(samples[0].parentFile, "tokens.json").readText())
                as Tokens
        assertEquals("koreacentral", answer.stt[0]!!.region)
        assertEquals(null, answer.stt[1])
    }

    @Test
    fun aBinaryFrameRoundTrips() {
        val frame = BinaryFrame.pack(BinaryFrame.TTS, 7, ByteArray(640))
        val (kind, seq, pcm) = BinaryFrame.unpack(frame)
        assertEquals(listOf<Any>(2, 7L, 640), listOf(kind, seq, pcm.size))
    }

    @Test
    fun controlMessagesKeepTypedValuesAndPasswordsOut() {
        val dir = samples[0].parentFile
        val act = wire.decodeFromString(LinkMessage.serializer(), File(dir, "act.json").readText()) as Act
        assertEquals("Typed(value=hidden)", act.actions[1].typed.toString())
        assertEquals(false, act.toString().contains("placeholder"))
        val seen =
            wire.decodeFromString(DeviceMessage.serializer(), File(dir, "observation.json").readText()) as Observation
        assertEquals(listOf(10, 40, 300, 70), seen.nodes[1].rect)
        assertThrows(IllegalArgumentException::class.java) {
            Node(1, 0, "edit", "Password", "x", listOf("password"), listOf(0, 0, 1, 1), null, listOf())
        }
        assertEquals(3, BinaryFrame.unpack(BinaryFrame.pack(BinaryFrame.SCREEN, 1, ByteArray(3))).first)
    }

    @Test
    fun samplesParse() {
        val dir = samples[0].parentFile
        val act = wire.decodeFromString(LinkMessage.serializer(), File(dir, "act.json").readText()) as Act
        assertEquals(true, act.actions.any { it.op == "open_link" && it.url != null })
        assertEquals(true, act.actions.any { it.typed?.part != null })
        val observe = wire.decodeFromString(LinkMessage.serializer(), File(dir, "observe.json").readText()) as Observe
        assertEquals("all", observe.monitor?.content)
        val seen =
            wire.decodeFromString(DeviceMessage.serializer(), File(dir, "observation.json").readText()) as Observation
        assertEquals(0, seen.nodes[0].monitor)
    }

    @Test
    fun lookAndLookedRoundTrip() {
        val dir = samples[0].parentFile
        val look = wire.decodeFromString(LinkMessage.serializer(), File(dir, "look.json").readText()) as Look
        assertEquals(listOf(true, "all"), listOf(look.screenshot, look.monitor?.content))
        val looked = wire.decodeFromString(DeviceMessage.serializer(), File(dir, "looked.json").readText()) as Looked
        assertEquals("ok", looked.outcome)
        val text =
            wire.encodeToString(
                DeviceMessage.serializer(),
                Looked("", null, emptyList(), false, 0, 0, 1, "failed", "n"),
            )
        assertEquals("n", (wire.decodeFromString(DeviceMessage.serializer(), text) as Looked).note)
        val bare =
            wire.decodeFromString(
                DeviceMessage.serializer(),
                """{"type":"looked","seq":1,"outcome":"failed","app":"","host":null,"nodes":[],"screenshot":false,"width":0,"height":0}""",
            )
        assertEquals(null, (bare as Looked).note) // `note` defaults to null, as in Python
    }

    @Test
    fun newStopsAndOutcomesPassThrough() {
        val snap = Snapshot("a", null, emptyList(), false, 1, 1)
        for (stop in listOf("blocked", "wrong_field")) {
            val text = wire.encodeToString(DeviceMessage.serializer(), ActResult(1, 0, stop, null, snap))
            assertEquals(stop, (wire.decodeFromString(DeviceMessage.serializer(), text) as ActResult).stop)
        }
        val ready = wire.encodeToString(DeviceMessage.serializer(), ControlReady("s", "no_border"))
        assertEquals("no_border", (wire.decodeFromString(DeviceMessage.serializer(), ready) as ControlReady).outcome)
        val act =
            wire.decodeFromString(
                LinkMessage.serializer(),
                """{"type":"act","seq":1,"actions":[{"op":"wait_text","text":"x","seconds":1.5,"width":3,"height":4,"monitor":2}]}""",
            ) as Act
        assertEquals(1.5, act.actions[0].seconds!!, 0.0)
        assertEquals("2", act.actions[0].monitor?.content)
    }

    @Test
    fun aBinaryFrameWithABadKindOrSeqIsRefused() {
        assertThrows(IllegalArgumentException::class.java) { BinaryFrame.pack(4, 0, ByteArray(0)) }
        assertThrows(IllegalArgumentException::class.java) { BinaryFrame.pack(1, 1L shl 32, ByteArray(0)) }
        assertThrows(IllegalArgumentException::class.java) { BinaryFrame.unpack(byteArrayOf(4, 0, 0, 0, 0)) }
    }

    /** The typing rule of shared/src/clark/common/credentials.py `site_allowed`, case by case (contracts/device). */
    @Test
    fun siteCasesPass() {
        val cases =
            Json.parseToJsonElement(File(samples[0].parentFile.parentFile, "site_cases.json").readText()).jsonArray
        assertEquals(20, cases.size)
        for (case in cases) {
            val c = case.jsonObject
            fun list(key: String) = c.getValue(key).jsonArray.map { it.jsonPrimitive.content }
            val host = c.getValue("host").jsonPrimitive.let { if (it.isString) it.content else null }
            assertEquals(
                c.toString(),
                c.getValue("expect").jsonPrimitive.content,
                siteAllowed(host, c.getValue("app").jsonPrimitive.content, list("apps"), list("sites")),
            )
        }
    }

    /** The `open_link` rule of clients/windows/src/clark/screen/act.py `link_ok`, case by case (contracts/device). */
    @Test
    fun linkCasesPass() {
        val cases =
            Json.parseToJsonElement(File(samples[0].parentFile.parentFile, "link_cases.json").readText()).jsonArray
        assertEquals(22, cases.size)
        for (case in cases) {
            val c = case.jsonObject
            val url = c.getValue("url").jsonPrimitive.content
            assertEquals(
                url,
                c.getValue("ok").jsonPrimitive.content.toBoolean(),
                com.aston4215.clark.control.linkOk(url),
            )
        }
    }

    @Test
    fun anUnknownFieldIsIgnoredAndAMissingOneBreaksTheContract() {
        assertEquals(
            Bye("expired"),
            wire.decodeFromString(LinkMessage.serializer(), """{"type":"bye","reason":"expired","extra":1}"""),
        )
        assertThrows(SerializationException::class.java) {
            wire.decodeFromString(LinkMessage.serializer(), """{"type":"bye"}""")
        }
    }
}
