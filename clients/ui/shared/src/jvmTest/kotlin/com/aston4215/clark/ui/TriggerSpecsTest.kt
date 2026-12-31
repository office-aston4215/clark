package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class TriggerSpecsTest {
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject

    private fun words(kind: String, spec: String, devices: Map<String, String> = emptyMap()) =
        specWords(kind, obj(spec), devices)

    @Test
    fun aCronTheControlsSayComesBackAsItself() {
        for (cron in
            listOf(
                "0 9 * * *",
                "30 18 * * 1-5",
                "5 8 * * 1",
                "0 9 * * 0,6",
                "0 9,18 * * *",
                "0,30 9,10 * * *",
                "0 7 31 * *",
                "*/15 * * * *",
                "* * * * *",
                "0 */6 * * *",
                "20 * * * *",
            )) assertEquals(cron, planOf(cron)?.let(::cronOf), cron)
        // written another way, it means the same
        assertEquals("0 9 * * 1-5", planOf("00 09 * * 1,2,3,4,5")?.let(::cronOf))
        assertEquals("0 9 * * 0", planOf("0 9 * * 7")?.let(::cronOf))
        assertEquals("0 9 * * *", planOf("0 9 * * 0-6")?.let(::cronOf))
    }

    @Test
    fun aCronWithNoControlsStaysText() {
        for (cron in
            listOf(
                "0 9 * 1 *",
                "0 9 1 * 1",
                "0 9 L * *",
                "0 9 * * MON",
                "0 9 * * 1#2",
                "0 9 1,15 * *",
                "0 9-17/2 * * *",
                "*/15 9 * * *",
                "*/90 * * * *",
                "0,30 */2 * * *",
                "0 24 * * *",
                "0 9 * *",
                "0 9 * * 5-1",
                "",
            )) assertNull(planOf(cron), cron)
        assertEquals("Schedule 0 9 L * *", cronWords("0 9 L * *"))
    }

    @Test
    fun controlsThatSayNoOneScheduleGiveNoCron() {
        assertNull(cronOf(Plan(Often.Days)))
        assertNull(cronOf(Plan(Often.Daily, listOf("09:00", "18:30")))) // cron would also run at 9:30 and 18:00
        assertEquals("0 9,18 * * *", cronOf(Plan(Often.Daily, listOf("18:00", "09:00"))))
        assertNull(cronOf(Plan(Often.Monthly, monthDay = 32)))
        assertNull(cronOf(Plan(Often.Hours, every = 24)))
        assertNull(cronOf(Plan(Often.Minutes, every = 0)))
    }

    @Test
    fun aScheduleIsSaidInWords() {
        assertEquals("Every day at 09:00 and 18:00", cronWords("0 9,18 * * *"))
        assertEquals("Weekdays at 18:30", cronWords("30 18 * * 1-5"))
        assertEquals("Every Friday and Sunday at 08:05", cronWords("5 8 * * 0,5"))
        assertEquals("Monthly on the 22nd at 09:00", cronWords("0 9 22 * *"))
        assertEquals("Every 5 minutes", cronWords("*/5 * * * *"))
        assertEquals("Every hour at minute 20", cronWords("20 * * * *"))
        assertEquals("Once, Thu, Dec 31 09:00", cronWords(null, "2020-12-31T00:00:00+00:00", "Asia/Seoul"))
    }

    @Test
    fun theNextTimeIsInTheSchedulesOwnZone() {
        val now = java.time.Instant.parse("2026-12-20T05:00:00Z")
        assertEquals("Mon, Dec 21 09:00", nextWhen("2026-12-21T00:00:00+00:00", "Asia/Seoul", now))
        assertEquals("today 23:30", nextWhen("2026-12-20T14:30:00+00:00", "Asia/Seoul", now))
    }

    @Test
    fun aOneTimeScheduleIsEditedInItsOwnZone() {
        assertEquals("2026-12-31" to "09:00", onceParts("2026-12-31T00:00:00+00:00", "Asia/Seoul"))
        assertEquals("2026-12-31T09:00", onceAt(" 2026-12-31 ", "09:00"))
        assertNull(onceAt("2026-02-30", "09:00"))
        assertNull(onceAt("2026-12-31", null))
    }

    @Test
    fun fileTypesAndPatternsAreTheSameThing() {
        for (types in listOf(emptySet(), setOf(FileType.Pdf), setOf(FileType.Pictures, FileType.Sheets))) assertEquals(
            types,
            typesOf(globOf(types)),
        )
        assertEquals("*.pdf", globOf(setOf(FileType.Pdf)))
        assertNull(typesOf("invoice-*.pdf"))
        assertNull(typesOf("*.jpg")) // only some of the pictures
    }

    @Test
    fun aFolderInsideAnAllowedOneIsAllowed() {
        val allowed = listOf("D:\\Mail\\", "E:/")
        assertEquals(true, insideAny("d:/mail/Attachments", allowed))
        assertEquals(true, insideAny("E:\\x", allowed))
        assertEquals(false, insideAny("D:\\Mailbox", allowed))
    }

    @Test
    fun eachKindReadsAsASentence() {
        assertEquals("New email" to "Inbox of me@x.com", words("gmail", """{"account":"me@x.com","label":"INBOX"}"""))
        assertEquals(
            "New email from a@x.com or @y.com",
            words("gmail", """{"account":"me@x.com","label":"INBOX","from":["a@x.com","@y.com"]}""").first,
        )
        val calendar = """{"account":"me@x.com","calendar":"primary""""
        assertEquals("Event added, changed or cancelled", words("calendar", "$calendar}").first)
        assertEquals(
            "10 minutes or 1 hour before an event",
            words("calendar", """$calendar,"before_minutes":[60,10],"on":[]}""").first,
        )
        assertEquals(
            "Battery below 20%" to "Phone. Runs once per crossing.",
            words("device", """{"field":"battery","below":20,"device":"d"}""", mapOf("d" to "Phone")),
        )
        assertEquals("Unlocked" to "Any device", words("device", """{"field":"locked","value":false}"""))
        assertEquals("Locked or unlocked", words("device", """{"field":"locked"}""").first)
        assertEquals(
            "Arrival at Gym" to "Between 07:00 and 10:30, Seoul time",
            words(
                "device",
                """{"field":"place","value":"Gym","on":"enter","between":["07:00","10:30"],"timezone":"Asia/Seoul"}""",
            ),
        )
        assertEquals("Departure from Home", words("device", """{"field":"at_home","value":false}""").first)
        assertEquals(
            "File added in Inbox" to "PDF · D:\\Inbox",
            words("file_watch", """{"folder":"D:\\Inbox","glob":"*.pdf","on":["created"]}"""),
        )
        assertEquals(
            "Heart rate above 120 bpm for 10 minutes",
            words("health", """{"kind":"heart_rate","above":120,"for_minutes":10}""").first,
        )
        assertEquals("Blood oxygen below 92%", words("health", """{"kind":"blood_oxygen","below":92}""").first)
        assertEquals("Awake", words("health", """{"kind":"sleep","value":"awake"}""").first)
        assertEquals(
            "Change in linear" to "list_issues, checked every 5 minutes",
            words("monitor", """{"server":"linear","tool":"list_issues","args":{},"every":300}"""),
        )
    }

    @Test
    fun aRowSaysWhetherItIsOffAndWhoMadeIt() {
        val t = """"kind":"webhook","spec":{"auth":"hmac"}"""
        assertEquals(
            "Webhook" to "Signed requests · Off · by mail",
            triggerWords(obj("""{$t,"enabled":false,"by":"mail"}""")),
        )
    }

    @Test
    fun aStoredTriggerOpensInItsForm() {
        assertEquals(TriggerKind.Location, formOf("device", obj("""{"field":"place","value":"Gym","on":"enter"}""")))
        assertEquals(TriggerKind.Location, formOf("device", obj("""{"field":"at_home","value":true}""")))
        assertEquals(TriggerKind.Device, formOf("device", obj("""{"field":"at_home"}""")))
        assertEquals(TriggerKind.File, formOf("file_watch", EMPTY))
    }
}
