package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject

class SettingsTest {
    private fun obj(text: String): JsonObject = Json.parseToJsonElement(text).jsonObject

    @Test
    fun keyStatesSayOrderLimitAndLastUse() {
        fun key(state: String, more: String = "") =
            obj("""{"provider":"anthropic","kind":"api_key","state":"$state"$more}""")
        assertEquals(listOf("First choice", "Fallback 2"), listOf(0, 2).map { keyLook(key("ok"), it).word })
        assertEquals("Waiting", keyLook(key("signing in"), null).word)
        assertEquals("Refused", keyLook(key("broken (unauthorized)"), null).word)
        assertEquals("No value", keyLook(key("missing value"), null).word)
        val limited =
            key(
                "limited",
                ""","limits":[{"model":"opus","until":"2026-12-18T18:00:00+09:00"},{"model":"haiku","until":"2026-12-19T18:00:00+09:00"}]""",
            )
        assertEquals("Limited until ${atWhen("2026-12-18T18:00:00+09:00")}", keyLook(limited, 0).word)
        assertEquals(
            listOf(
                "opus is limited until ${atWhen("2026-12-18T18:00:00+09:00")}",
                "haiku is limited until ${atWhen("2026-12-19T18:00:00+09:00")}",
            ),
            keyNotes(limited),
        )
        assertEquals(
            listOf("Used last ${atWhen("2026-12-18T14:02:00+09:00")}"),
            keyNotes(key("ok", ""","used_at":"2026-12-18T14:02:00+09:00"""")),
        )
        assertEquals(emptyList(), keyNotes(key("ok")))
    }

    @Test
    fun aRefusedKeyHasNoPlaceAndALimitedOneKeepsIt() {
        val (_, places) =
            byProvider(
                obj(
                    """{"keys":[
            {"id":"a","provider":"openai","priority":1,"state":"broken (unauthorized)"},{"id":"b","provider":"openai","priority":2,"state":"limited"},
            {"id":"c","provider":"openai","priority":3,"state":"ok"}]}"""
                )
            )
        assertEquals(mapOf<String?, Int>("b" to 0, "c" to 1), places)
    }

    @Test
    fun aSignInEndsOnlyByItsOwnState() {
        val view =
            obj("""{"sign_ins":[{"id":"a","state":"failed","until":"x"},{"id":"b","state":"waiting","until":"x"}]}""")
        assertEquals("failed", signInState(view, "a", true))
        assertEquals("waiting", signInState(view, "b", true))
        assertEquals("waiting", signInState(view, "c", false)) // the snapshot is older than the sign-in
        assertEquals("gone", signInState(view, "c", true))
    }

    @Test
    fun aVoiceEntryShowsOnlyWhatItsProviderReads() {
        assertEquals("ElevenLabs scribe_v1", voiceName(obj("""{"provider":"elevenlabs","model":"scribe_v1"}""")))
        assertEquals("Local", voiceName(obj("""{"provider":"local","model":"whisper"}""")))
        assertEquals(
            "Built-in speech" to "Windows or Android, on each device · voice Heami",
            obj("""{"provider":"system","voice":"Heami"}""").let { voiceName(it) to voiceSub(it, "tts") },
        )
        assertEquals("Cloud", voiceSub(obj("""{"provider":"azure","voice":"x"}"""), "stt"))
    }

    @Test
    fun onlyAModelThatCanRunNowIsOffered() {
        val catalog =
            obj(
                """{"providers":[
            {"provider":"anthropic","state":"ok","models":[{"id":"a","name":"A","until":null},{"id":"b","name":"B","until":"2026-12-20T16:40:00+09:00"}]},
            {"provider":"google","state":"not_reached","models":[{"id":"g","name":"G","until":null}]},
            {"provider":"local","state":"stopped","models":[{"id":"q","name":"q","until":null}]}]}"""
            )
        assertEquals(listOf("anthropic/a" to "A"), modelChoices(catalog))
        assertEquals("G", listedName(catalog, "google/g")) // the one in use keeps its name
        assertEquals("Claude Haiku 5.5", listedName(null, "anthropic/claude-haiku-5-5"))
    }

    @Test
    fun aDraggedRowLandsWhereItIsDropped() {
        assertEquals(listOf("b", "c", "a"), listOf("a", "b", "c").moved(0, 2))
        assertEquals(listOf("c", "a", "b"), listOf("a", "b", "c").moved(2, 0))
        assertEquals(1, dropIndex(0, 27f, 45f, 3)) // past half a row
        assertEquals(0, dropIndex(0, 20f, 45f, 3))
        assertEquals(2, dropIndex(1, 500f, 45f, 3)) // held inside the list
        assertEquals(0, dropIndex(1, -500f, 45f, 3))
    }

    @Test
    fun aNumberFieldTakesWhatItsSettingTakes() {
        assertEquals("30", settingNumber("30").toString())
        assertEquals("1.5", settingNumber("1.5", decimals = true).toString())
        assertEquals("0", settingNumber("0", min = 0).toString())
        for (bad in listOf("", "0", "-3", "1.5", "ten")) assertNull(settingNumber(bad), bad)
        for (bad in listOf("0", "-1", "NaN", "Infinity")) assertNull(settingNumber(bad, decimals = true), bad)
    }

    @Test
    fun theSearchFindsSettingsByTheirNameOrTheirPage() {
        assertEquals("Ring for" to SettingsPage.Calls, findSettings("ring f").single())
        assertEquals(SettingsPage.Calls.settings.size, findSettings("calls and").size)
        assertTrue(findSettings("e").size > 10) // the page says how many it leaves out
        assertEquals(emptyList(), findSettings("nothing like it"))
    }

    @Test
    fun aRestoreSaysWhatItReplacesAndHowTheLastOneEnded() {
        val file = obj("""{"created_at":"2026-12-18T04:00:00+09:00"}""")
        fun rows(mode: String) = restoreRows(file, mode).associate { it.second to it.third }
        assertTrue("Run setup" in rows("hosted").getValue("Afterwards") && "Afterwards" !in rows("local"))
        assertTrue("keys, passwords and tokens" in rows("local").getValue("Replaced"))
        assertTrue("since Dec 18" in rows("local").getValue("Lost"))
        fun ended(result: String) =
            lastRestore(obj("""{"at":"2026-12-18T04:00:00+09:00","name":"x","result":"$result","error":"boom"}"""))!!
        assertTrue(ended("failed").first.startsWith("Restore failed") && ended("failed").second == "boom")
        assertTrue(ended("refused").first.startsWith("Restore refused") && ended("started").second != "boom")
        assertNull(ended("ok").second)
        assertNull(lastRestore(null))
    }

    @Test
    fun aRestoreTestSaysOnlyWhatItCompared() {
        assertEquals(
            "The backup of today 04:00 passed",
            drillWords(obj("""{"counted":true,"differs":[]}"""), "today 04:00"),
        )
        assertTrue("public.tasks" in drillWords(obj("""{"counted":true,"differs":["public.tasks"]}"""), "x"))
        assertTrue("passed" !in drillWords(obj("""{"counted":false,"differs":[]}"""), "x"))
    }

    @Test
    fun historyInPlainWords() {
        assertEquals("412 MB", size(412_000_000))
        assertEquals("1.4 GB", size(1_400_000_000))
        assertEquals("1.18", seconds(1180))
        assertEquals("0.31", seconds(310))
        val row =
            obj(
                """{"actor":"ui-api","action":"key.replace","target":"k2","details":{"provider":"anthropic","label":"Work","device":"d2"}}"""
            )
        assertEquals("Galaxy S26 Ultra", auditWho(row, obj("""{"d2":"Galaxy S26 Ultra"}""")))
        assertEquals("Replaced a key", auditAction("key.replace"))
        assertEquals("some.new", auditAction("some.new"))
        assertEquals("Anthropic · Work", auditWhat(row))
        assertEquals("Clark", auditWho(obj("""{"actor":"system"}"""), null))
        assertEquals("", auditWho(obj("""{"actor":"system","action":"setting.set"}"""), null)) // the owner's own change
        assertEquals("mail", auditWho(obj("""{"actor":"agent:mail"}"""), null))
        assertEquals(
            listOf("A backup failed", "Made a backup"),
            listOf(auditAction("backup.run", "failed"), auditAction("backup.run", "ok")),
        )
        assertEquals(
            "Ring for · 30",
            auditWhat(obj("""{"action":"setting.set","target":"call.ring_seconds","details":{"old":20,"new":30}}""")),
        )
        assertEquals("notion", auditWhat(obj("""{"action":"mcp.add","target":"notion","details":{"device":"d1"}}""")))
    }

    @Test
    fun anAuditRowIsOneSentenceAndCanBeSearched() {
        val devices = obj("""{"d1":"Main PC"}""")
        val row =
            obj(
                """{"action":"setting.set","target":"call.ring_seconds","details":{"new":30,"device":"d1"},"actor":"system"}"""
            )
        assertEquals("Changed a setting: Ring for · 30", auditSentence(row, devices))
        assertEquals("On Main PC", auditBy(row, devices))
        assertEquals("By mail", auditBy(obj("""{"action":"tool.call","actor":"agent:mail"}"""), devices))
        assertNull(auditBy(obj("""{"action":"setting.set","actor":"system"}"""), devices)) // the row does not say
        assertEquals("some.new", auditSentence(obj("""{"action":"some.new","actor":"system"}"""), null))
        for (q in listOf("ring", "main pc", "setting.set", " ")) assertTrue(auditHas(row, devices, q), q)
        assertTrue(!auditHas(row, devices, "backup"))
    }

    @Test
    fun aContextSizeIsItsFiveNumbers() {
        fun stored(size: ContextSize) = JsonObject(size.bundle.mapValues { JsonPrimitive(it.value) })
        for (s in ContextSize.entries) assertEquals(s, contextSize(stored(s)))
        // Standard is what the migrations seed
        assertEquals(
            ContextSize.Standard,
            contextSize(obj("""{"facts":40,"episodes":30,"days":7,"entities":20,"contradictions":10}""")),
        )
        assertNull(contextSize(JsonObject(stored(ContextSize.Standard) + ("facts" to JsonPrimitive(41)))))
        assertNull(contextSize(null as JsonObject?))
    }

    @Test
    fun aZoneIsFoundByItsCity() {
        assertEquals("America/New_York", findZones("new york").first())
        assertEquals("Asia/Seoul", findZones("seoul").single())
        assertEquals("New York", cityOf("America/New_York"))
        assertTrue("Asia/Seoul" in findZones("") && findZones("nowhere").isEmpty())
        assertTrue(findZones("a").none { it.startsWith("Etc/") })
    }

    @Test
    fun secondsAreSaidInTheirUnit() {
        assertEquals(
            listOf("5 minutes", "1 minute", "90 seconds", "2.5 seconds"),
            listOf("300", "60", "90", "2.5").map(::spanWords),
        )
    }

    @Test
    fun aVoiceIsNamedFromItsProvidersList() {
        val list = obj("""{"voices":[{"id":"F1","name":"Female 1"},{"id":"M1","name":"Male 1"}],"default":"F1"}""")
        val e = obj("""{"provider":"local","voice":"M1"}""")
        assertEquals("Main PC · voice Male 1", voiceSub(e, "tts", list))
        assertEquals("Main PC · voice M1", voiceSub(e, "tts"))
        assertEquals(listOf("" to "Default (Female 1)", "F1" to "Female 1", "M1" to "Male 1"), voiceChoices(list))
        assertEquals(listOf("" to "Default"), voiceChoices(null))
        assertEquals(obj("""{"provider":"local"}"""), withVoice(e, ""))
        assertEquals(obj("""{"provider":"local","voice":"F1"}"""), withVoice(e, "F1"))
    }

    @Test
    fun aVoiceProviderWithoutAUsableKeySaysSo() {
        val keys =
            listOf(
                obj("""{"provider":"elevenlabs","state":"missing value"}"""),
                obj("""{"provider":"azure","state":"ok"}"""),
            )
        fun look(provider: String) = voiceLook(obj("""{"provider":"$provider"}"""), 0, keys)
        assertEquals("No key" to C.warn, look("elevenlabs").let { it.word to it.dot })
        assertEquals("First choice" to C.ok, look("azure").let { it.word to it.dot })
        assertEquals("First choice" to C.fg4, look("local").let { it.word to it.dot })
    }
}
