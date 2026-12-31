package com.aston4215.clark.ui

import java.io.File
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertIs
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class ContractTest {
    private val samples = File(System.getProperty("clark.uiSamples"))

    private fun sample(type: String) = samples.resolve("$type.json").readText()

    @Test
    fun everyAppSampleParsesAndRoundTrips() {
        for (type in listOf("hello", "auth", "call", "watch", "unwatch", "patches")) {
            val message = uiWire.decodeFromString(AppMessage.serializer(), sample(type))
            assertEquals(
                message,
                uiWire.decodeFromString(
                    AppMessage.serializer(),
                    uiWire.encodeToString(AppMessage.serializer(), message),
                ),
            )
        }
    }

    @Test
    fun everyApiSampleParses() {
        assertIs<Welcome>(uiWire.decodeFromString(ApiMessage.serializer(), sample("welcome")))
        assertEquals("invalid", (uiWire.decodeFromString(ApiMessage.serializer(), sample("result")) as Outcome).code)
        assertIs<View>(uiWire.decodeFromString(ApiMessage.serializer(), sample("view")))
        assertIs<Bye>(uiWire.decodeFromString(ApiMessage.serializer(), sample("bye")))
        assertIs<Patch>(uiWire.decodeFromString(ApiMessage.serializer(), sample("patch")))
        assertIs<Feed>(uiWire.decodeFromString(ApiMessage.serializer(), sample("feed")))
    }

    @Test
    fun theHelloSendsThisAppsProtocol() {
        val sent =
            Json.parseToJsonElement(uiWire.encodeToString(AppMessage.serializer(), Hello(token = "t", deviceId = "d")))
                .jsonObject
        assertEquals(Json.parseToJsonElement(sample("hello")).jsonObject["protocol"], sent["protocol"])
        assertEquals("Hello(token=hidden)", Hello(token = "t", deviceId = "d").toString())
    }
}
