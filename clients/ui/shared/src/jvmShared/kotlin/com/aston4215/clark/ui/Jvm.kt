package com.aston4215.clark.ui

import java.util.UUID
import java.util.concurrent.TimeUnit
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response
import okhttp3.WebSocket
import okhttp3.WebSocketListener

actual fun nowSeconds(): Long = System.currentTimeMillis() / 1000

actual fun newId(): String = UUID.randomUUID().toString()

actual fun newSealKey(): Pair<ByteArray, String> = Seal.newKey()

actual fun unsealed(private: ByteArray, sealed: String): String = Seal.unseal(private, sealed)

actual fun sealTo(recipient: String, text: String): String = Seal.seal(recipient, text)

private fun local(iso: String): java.time.ZonedDateTime? = runCatching {
    java.time.OffsetDateTime.parse(iso).atZoneSameInstant(java.time.ZoneId.systemDefault())
}
    .getOrNull()

actual fun clockTime(iso: String): String =
    local(iso)?.format(java.time.format.DateTimeFormatter.ofPattern("HH:mm")) ?: ""

actual fun dayLabel(iso: String): String {
    val day = local(iso)?.toLocalDate() ?: return ""
    val today = java.time.LocalDate.now()
    return when (day) {
        today -> "Today"
        today.minusDays(1) -> "Yesterday"
        today.plusDays(1) -> "Tomorrow"
        else -> day.format(java.time.format.DateTimeFormatter.ofPattern("EEE, MMM d", java.util.Locale.ENGLISH))
    }
}

actual fun chatDay(iso: String): String {
    val day = local(iso)?.toLocalDate() ?: return ""
    val today = java.time.LocalDate.now()
    return when {
        day == today -> "Today"
        day == today.minusDays(1) -> "Yesterday"
        else ->
            day.format(
                java.time.format.DateTimeFormatter.ofPattern(
                    if (day.year == today.year) "MMM d" else "MMM d, yyyy",
                    java.util.Locale.ENGLISH,
                )
            )
    }
}

actual fun epochIso(seconds: Long): String =
    java.time.Instant.ofEpochSecond(seconds).atOffset(java.time.ZoneOffset.UTC).toString()

actual fun longDate(iso: String): String =
    local(iso)?.format(java.time.format.DateTimeFormatter.ofPattern("EEEE, MMMM d", java.util.Locale.ENGLISH)) ?: ""

actual fun isoDay(iso: String): String = local(iso)?.toLocalDate()?.toString() ?: ""

actual fun isoAt(date: String, time: String): String? = runCatching {
    java.time.LocalDate.parse(date)
        .atTime(java.time.LocalTime.parse(time))
        .atZone(java.time.ZoneId.systemDefault())
        .toOffsetDateTime()
        .toString()
}
    .getOrNull()

actual fun secondsSince(iso: String): Long? = runCatching {
    java.time.Duration.between(java.time.OffsetDateTime.parse(iso).toInstant(), java.time.Instant.now()).seconds
}
    .getOrNull()

/**
 * The ui-api socket on both JVM targets; [url] is asked on each attempt, [main] is its [target]; its listener runs on
 * OkHttp's thread and only hands events over.
 */
class OkHttpConnector(
    private val url: () -> String,
    private val main: () -> String,
    private val http: OkHttpClient = OkHttpClient.Builder().pingInterval(20, TimeUnit.SECONDS).build(),
) : Connector {
    override fun target() = main()

    override fun open(onText: (String) -> Unit, onClosed: (Int, String) -> Unit): Transport {
        val socket =
            http.newWebSocket(
                Request.Builder().url(url()).build(),
                object : WebSocketListener() {
                    override fun onMessage(webSocket: WebSocket, text: String) = onText(text)

                    /**
                     * The server closes: OkHttp calls [onClosed], with the server's code, only once this side has
                     * closed too.
                     */
                    override fun onClosing(webSocket: WebSocket, code: Int, reason: String) {
                        webSocket.close(1000, null)
                    }

                    override fun onClosed(webSocket: WebSocket, code: Int, reason: String) = onClosed(code, reason)

                    override fun onFailure(webSocket: WebSocket, t: Throwable, response: Response?) =
                        onClosed(0, t::class.simpleName ?: "failure")
                },
            )
        return object : Transport {
            override fun send(text: String) = socket.send(text)

            override fun close() {
                socket.close(1000, null)
            }
        }
    }
}

actual fun isoSeconds(iso: String): Long = runCatching {
    java.time.OffsetDateTime.parse(iso).toEpochSecond()
}
    .getOrDefault(0L)
