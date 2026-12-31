package com.aston4215.clark.link

/** The Main Computer is told as silent after this long without one answer. */
const val OUTAGE_MS = 300_000L
private const val STEADY_MS = 120_000L // failures further apart than this had the phone asleep between them

/**
 * Tells the owner that the Main Computer went silent. Its own alerts come from it, so only the phone can say this one.
 * Fed by the link's attempts: an alert once none was answered for OUTAGE_MS while the phone itself had internet, and
 * never a second one before an answer. The last two attempts must follow each other: the first one after a sleep fails
 * while the radio is still waking up. `onSilent`: the first failure, for an alarm that wakes a sleeping phone.
 */
class Outage(
    private val now: () -> Long,
    private val online: () -> Boolean,
    private val onSilent: () -> Unit,
    private val onOutage: (Long) -> Unit, // how long it has been silent
    private val onAnswered: () -> Unit,
) {
    private var since: Long? = null
    private var last = 0L
    private var told = false

    @Synchronized
    fun attempt(answered: Boolean) {
        if (answered) {
            since = null
            told = false
            return onAnswered()
        }
        if (!online()) return offline()
        val t = now()
        val start =
            since
                ?: t.also {
                    since = it
                    onSilent()
                }
        val steady = t - last <= STEADY_MS
        last = t
        if (told || !steady || t - start < OUTAGE_MS) return
        told = true
        onOutage(t - start)
    }

    /** The phone lost its own internet: what failed before says nothing any more. */
    @Synchronized
    fun offline() {
        since = null
    }
}
