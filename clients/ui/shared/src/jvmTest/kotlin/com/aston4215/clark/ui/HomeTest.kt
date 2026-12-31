package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class HomeTest {
    private fun json(s: String) = Json.parseToJsonElement(s).jsonObject

    private val status =
        json(
            """{"now": "2026-12-20T05:00:09Z", "processes": [
        {"name": "voice", "at": "2026-12-20T05:00:00Z", "up": true}, {"name": "llm", "at": null, "up": false}]}"""
        )

    @Test
    fun aNewerReadingReplacesTheSlowerStatusAndBringsItsOwnClock() {
        val beats =
            json(
                """{"now": "2026-12-20T05:02:00Z", "processes": [{"name": "voice", "at": "2026-12-20T05:00:10Z", "up": false}]}"""
            )
        assertEquals(listOf(false, false), processes(status, beats).map { it.flag("up") })
        assertEquals(listOf(110L, null), processes(status, beats).map { age(it, beats) })
        assertEquals(listOf(true, false), processes(status, null).map { it.flag("up") }) // no beats yet
        assertEquals(listOf(9L, null), processes(status, null).map { age(it, status) })
    }

    private fun event(start: String, end: String, allDay: Boolean = false) =
        args("start" to start, "end" to end, "all_day" to allDay)

    @Test
    fun anEventShowsOnEveryDayItRuns() {
        val zone = java.util.TimeZone.getDefault()
        java.util.TimeZone.setDefault(java.util.TimeZone.getTimeZone("Asia/Seoul"))
        try {
            val day = Day("2026-12-20T14:05:00+09:00")
            assertEquals("15:00" to null, day.time(event("2026-12-20T15:00:00+09:00", "2026-12-20T16:00:00+09:00")))
            assertEquals(
                "Now" to "until 15:00",
                day.time(event("2026-12-19T22:00:00+09:00", "2026-12-20T15:00:00+09:00")),
            )
            assertEquals("All day" to null, day.time(event("2026-12-19T22:00:00+09:00", "2026-12-21T09:00:00+09:00")))
            assertEquals("All day" to null, day.time(event("2026-12-18", "2026-12-21", allDay = true)))
            assertEquals(null, day.time(event("2026-12-18", "2026-12-20", allDay = true))) // its end is not part of it
            assertEquals(null, day.time(event("2026-12-19T22:00:00+09:00", "2026-12-20T09:00:00+09:00"))) // over
            assertEquals(null, day.time(event("2026-12-21T09:00:00+09:00", "2026-12-21T10:00:00+09:00")))
            assertEquals("All day" to null, day.next().time(event("2026-12-21", "2026-12-22", allDay = true)))
        } finally {
            java.util.TimeZone.setDefault(zone)
        }
    }

    private val usage =
        json(
            """{"prompt": 128300000, "output": 13500000, "prompt_usd": 384.9, "output_usd": 202.5,
        "priced": true, "unpriced": [], "providers": [{"name": "anthropic", "tokens": 96200000, "usd": 500.0}],
        "days": [{"date": "2026-12-20", "parts": [12, 7, 1], "usd": [0.5, 0.25, 0.0]}]}"""
        )

    @Test
    fun theCardsFiguresFollowTheUnitTheOwnerChose() {
        val day = usage.rows("days").first()
        for ((unit, want) in mapOf(UsageUnit.Tokens to "141.8M", UsageUnit.Usd to "$587.40")) {
            assertEquals(
                want,
                usageWord(
                    unit,
                    (usage.long("prompt") ?: 0) + (usage.long("output") ?: 0),
                    (usage.num("prompt_usd") ?: 0.0) + (usage.num("output_usd") ?: 0.0),
                ),
            )
        }
        assertEquals("96.2M", usageWord(UsageUnit.Tokens, 96_200_000, 500.0))
        assertEquals("$500.00", usageWord(UsageUnit.Usd, 96_200_000, 500.0))
        assertEquals(listOf(12.0, 7.0, 1.0), usageStack(day, UsageUnit.Tokens))
        assertEquals(listOf(0.5, 0.25, 0.0), usageStack(day, UsageUnit.Usd))
    }

    @Test
    fun dollarsSayInTheTitleThatTheyAreAConversionAndTokensSayNothing() {
        assertEquals("Usage · last 30 days", usageTitle(usage, UsageUnit.Tokens))
        assertEquals("Usage · last 30 days · list prices", usageTitle(usage, UsageUnit.Usd))
        val unread = json("""{"priced": false}""")
        assertEquals("Usage · last 30 days · no prices yet", usageTitle(unread, UsageUnit.Usd))
        assertEquals("Usage · last 30 days", usageTitle(unread, UsageUnit.Tokens))
    }

    @Test
    fun aModelWithNoPriceIsNamedTheSameWayAsOnTheKeys() {
        assertEquals(null, unpricedWord(usage))
        assertEquals(
            "No known price for a, b: its use is not in these numbers.",
            unpricedWord(json("""{"unpriced": ["a", "b"]}""")),
        )
    }

    @Test
    fun theChosenUnitComesBackFromTheStoreAndAStrangeOneIsTokens() {
        assertEquals(UsageUnit.Usd, usageUnit("usd"))
        assertEquals(UsageUnit.Tokens, usageUnit("tokens"))
        for (odd in listOf(null, "", "won", "Tokens")) assertEquals(UsageUnit.Tokens, usageUnit(odd), odd)
    }

    @Test
    fun anUnreadCalendarIsNotAnEmptyDay() {
        fun cal(accounts: Int, none: String = "", bad: String = "") =
            json("""{"accounts": $accounts, "no_permission": [$none], "problems": [$bad]}""")
        assertEquals(listOf("No Google account connected (Connections)"), unread(cal(0)))
        assertEquals(
            listOf("Calendar access not granted: a@x.com", "Calendar not readable: b@x.com"),
            unread(cal(3, "\"a@x.com\"", "\"b@x.com\"")),
        )
        assertEquals(
            listOf("Sign-in expired (Connections): c@x.com"),
            unread(json("""{"accounts": 1, "signed_out": ["c@x.com"]}""")),
        )
        assertEquals(emptyList(), unread(cal(1)))
    }
}
