package com.aston4215.clark.ui

// Times as the pages write them, in the device's zone.

/** "14:02" from an ISO time; the local zone is the device's. */
expect fun clockTime(iso: String): String

/** "Today", "Yesterday" or "Mon, Dec 14" for an ISO time, in the device's zone. */
expect fun dayLabel(iso: String): String

/** The conversation's day line: "Today", "Yesterday", "Dec 14", or "Dec 14, 2025" in another year. */
expect fun chatDay(iso: String): String

/** Seconds since an ISO time (negative: in the future); null when it does not parse. */
expect fun secondsSince(iso: String): Long?

/** Epoch seconds as an ISO instant (for [clockTime]). */
expect fun epochIso(seconds: Long): String

/** An ISO time as epoch seconds (0 when it does not parse). */
expect fun isoSeconds(iso: String): Long

/** "14:04" today, else "Dec 19", in the device's zone. */
expect fun shortWhen(iso: String): String

/** "Nov 21" for an ISO date. */
expect fun monthDay(date: String): String // a date or a time

/** "Sunday, December 20" in the device's zone. */
expect fun longDate(iso: String): String

/** "2026-12-28" for an ISO time, in the device's zone. */
expect fun isoDay(iso: String): String

/**
 * The ISO time of a day ("2026-12-28") and a clock time ("09:00") in the device's zone; null when either is not one.
 */
expect fun isoAt(date: String, time: String): String?
