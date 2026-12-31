package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertFalse
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class KeyBudgetTest {
    private fun key(kind: String, spans: String, more: String = "") =
        Json.parseToJsonElement(
                """{"provider":"openai","label":"Work","kind":"$kind","usage":{"unit":"usd"$more,"spans":[$spans]}}"""
            )
            .jsonObject

    @Test
    fun amountsInTheirUnit() {
        assertEquals(listOf("$4.10", "$1,234.50", "$0.00"), listOf(4.1, 1234.5, 0.001).map { amount(it, "usd") })
        assertEquals("72,400", amount(72400.0, "characters"))
        assertEquals(listOf("1.5", "10", "0"), listOf(1.5, 10.0, 0.0).map { amount(it, "hours") })
    }

    @Test
    fun aSpanSaysWhenItRefreshesOrWhyItHasNoNumber() {
        val at = "2026-12-28T09:00:00+09:00"
        val read = ""","read_at":"2026-12-23T04:58:00+00:00""""
        fun span(percent: String, refresh: String) = """{"span":"week","percent":$percent,"refresh_at":$refresh}"""
        assertEquals("Refreshes ${atWhen(at)}", refreshWord(key("token", span("41", "\"$at\""), read), Span.Week))
        assertEquals(
            "Refreshed ${atWhen(at)}, not read since",
            refreshWord(key("token", span("null", "\"$at\""), read), Span.Week),
        )
        assertEquals("No limit on this plan", refreshWord(key("token", span("null", "null"), read), Span.Week))
        assertEquals("Not read yet", refreshWord(key("token", span("null", "null")), Span.Week))
        assertEquals("", refreshWord(key("api_key", span("null", "null")), Span.Week))
        assertEquals("—", percentWord(null))
    }

    @Test
    fun aDraftIsReadyWhenEveryAmountHasItsRefresh() {
        assertTrue(BudgetDraft().ok) // empty: not tracked
        assertTrue(BudgetDraft("5", "2026-12-23", "18:00").ok)
        for (bad in
            listOf(
                BudgetDraft("5"),
                BudgetDraft("0", "2026-12-23", "18:00"),
                BudgetDraft("x", "2026-12-23", "18:00"),
                BudgetDraft("5", "2026-02-30", "18:00"),
                BudgetDraft("5", "2026-12-23", "24:10"),
            )) assertFalse(bad.ok, "$bad")
    }

    @Test
    fun thousandsCommasAreReadOnlyWhereTheyBelong() {
        fun number(typed: String) = BudgetDraft(typed).number
        assertEquals(listOf(1234.5, 100000.0, 1234567.0), listOf("1,234.50", "100,000", " 1,234,567 ").map(::number))
        for (bad in listOf("5,5", "1,23", "1,2345", "0,500", ",500", "1,000,")) assertEquals(null, number(bad), bad)
    }

    @Test
    fun theFormShowsAStoredAmountInPlainDigits() {
        for ((stored, shown) in
            listOf(
                10000000.55 to "10000000.55",
                0.0001 to "0.0001",
                5.0 to "5",
                4.1 to "4.1",
                100000000.0 to "100000000",
                1.0E21 to "1000000000000000000000",
            )) {
            val d = draft(args("amount" to stored))
            assertEquals(shown, d.amount)
            assertEquals(stored, d.number)
        }
    }

    @Test
    fun aMeterWarnsAt80AndIsFullAt100() {
        val percents = listOf(null, 79.0, 80.0, 99.0, 100.0)
        assertEquals(listOf(C.fg3, C.fg, C.warn, C.warn, C.danger), percents.map { usageColor(it, false) })
        assertEquals(listOf(C.fg3, C.fg, C.warn, C.warn, C.dangerFg), percents.map { usageColor(it, true) })
    }

    @Test
    fun theAmountIsSentAsTheNumberTyped() {
        val sent =
            budgetArgs(
                key("api_key", ""),
                listOf(
                    BudgetDraft("0.0001", "2026-12-23", "18:00"),
                    BudgetDraft("1,234.50", "2026-12-28", "09:00"),
                    BudgetDraft(),
                ),
            )
        assertEquals(listOf(0.0001, 1234.5), listOf("five_hour", "week").map { sent.obj(it)!!.num("amount") })
    }

    @Test
    fun onlyTheSpansWithAnAmountAreSent() {
        val sent =
            budgetArgs(
                key("api_key", ""),
                listOf(BudgetDraft(), BudgetDraft("40", "2026-12-28", "09:00"), BudgetDraft()),
            )
        assertEquals(setOf("provider", "label", "week"), sent.keys)
        val at = sent.obj("week")!!.str("refresh_at")!!
        assertEquals("2026-12-28" to "09:00", isoDay(at) to clockTime(at))
    }
}
