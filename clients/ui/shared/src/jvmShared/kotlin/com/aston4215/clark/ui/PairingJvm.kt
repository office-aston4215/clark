package com.aston4215.clark.ui

import java.io.IOException
import java.util.concurrent.TimeUnit
import javax.net.ssl.SSLException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import okhttp3.OkHttpClient
import okhttp3.Request

/** No redirect is followed: the host shown is the one asked. */
private val lookup by lazy {
    OkHttpClient.Builder().callTimeout(20, TimeUnit.SECONDS).followRedirects(false).build()
}

actual suspend fun findMainPc(host: String, code: String): PairAnswer = lookUp("https://$host", host, code)

internal suspend fun lookUp(base: String, host: String, code: String): PairAnswer =
    withContext(Dispatchers.IO) {
        if (!Regex("[0-9]{6}").matches(code)) return@withContext pairAnswer(host, 404, null, "unknown_code")
        val request = Request.Builder().url("$base/ui/pair/find").header("Clark-Pairing-Code", code).build()
        try {
            lookup.newCall(request).execute().use { response ->
                val said = jsonObject(response.peekBody(4096).string())
                pairAnswer(host, response.code, said?.str("host"), said?.str("error"))
            }
        } catch (e: SSLException) {
            PairAnswer(null, "The connection to $host is not secure (${e::class.simpleName}).")
        } catch (e: IOException) {
            PairAnswer(null, "Cannot reach $host. Check this device's network connection.")
        }
    }
