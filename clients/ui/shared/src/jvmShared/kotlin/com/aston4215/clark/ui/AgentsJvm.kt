package com.aston4215.clark.ui

import java.time.LocalDate
import java.time.OffsetDateTime
import java.time.ZoneId
import java.time.format.DateTimeFormatter
import java.util.Locale

private val monthDayFormat = DateTimeFormatter.ofPattern("MMM d", Locale.ENGLISH)

actual fun shortWhen(iso: String): String {
    val at =
        runCatching { OffsetDateTime.parse(iso).atZoneSameInstant(ZoneId.systemDefault()) }.getOrNull() ?: return ""
    return if (at.toLocalDate() == LocalDate.now()) clockTime(iso) else at.format(monthDayFormat)
}

actual fun monthDay(date: String): String =
    runCatching { LocalDate.parse(date).format(monthDayFormat) }.getOrNull()
        ?: runCatching { OffsetDateTime.parse(date).atZoneSameInstant(ZoneId.systemDefault()).format(monthDayFormat) }
            .getOrDefault(date)
