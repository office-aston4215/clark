package com.aston4215.clark.link

import com.aston4215.clark.BuildConfig
import com.aston4215.clark.wire
import java.util.concurrent.TimeUnit
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import kotlinx.serialization.json.long
import kotlinx.serialization.json.put
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/** The hosted sign-in project (D-AY): the same one the Windows app and device-link use. */
const val HOSTED_URL = "https://lnnqtagjkkyzbnltcphf.supabase.co"

/**
 * Seconds of silence one connect, read or write may take (as Python `http_pool.SILENCE_SECONDS`); there is no total
 * limit.
 */
const val SILENCE_SECONDS = 120L

/** One client for the app: OkHttp shares its connection pool and threads between calls. */
val http =
    OkHttpClient.Builder()
        .connectTimeout(SILENCE_SECONDS, TimeUnit.SECONDS)
        .readTimeout(SILENCE_SECONDS, TimeUnit.SECONDS)
        .writeTimeout(SILENCE_SECONDS, TimeUnit.SECONDS)
        .build()

class Session(val accessToken: String, val refreshToken: String, val expiresAt: Long, val userId: String) {
    override fun toString() = "Session(user=$userId, expiresAt=$expiresAt)" // never the tokens
}

/**
 * A hosted call failed. `reason` is GoTrue's error code only; a password, code or token never goes into it. `gotrue` is
 * true when the body was GoTrue's own JSON (error_code or error); a proxy's 403 page is not.
 */
class HostedError(val reason: String, val status: Int?, val gotrue: Boolean) : Exception(reason) {
    /**
     * A definite refusal by GoTrue: the refresh token cannot work again. 408 and 429 are a timeout and the rate limit.
     */
    val dead
        get() = gotrue && status != null && status in 400..499 && status != 408 && status != 429
}

/**
 * The calls of shared/src/clark/common/hosted.py: password grant, then the verified TOTP factor's challenge and verify.
 */
class Hosted(
    private val url: String = HOSTED_URL,
    private val publishableKey: String = BuildConfig.HOSTED_PUBLISHABLE_KEY,
) {
    fun signIn(email: String, password: String, totp: String): Session {
        val first =
            post(
                "/token?grant_type=password",
                buildJsonObject {
                    put("email", email)
                    put("password", password)
                },
            )
        val factor =
            first
                .getValue("user")
                .jsonObject["factors"]
                ?.jsonArray
                ?.map { it.jsonObject }
                ?.firstOrNull {
                    it["factor_type"]?.jsonPrimitive?.content == "totp" &&
                        it["status"]?.jsonPrimitive?.content == "verified"
                } ?: throw HostedError("no_totp_factor", null, false)
        val id = factor.getValue("id").jsonPrimitive.content
        val bearer = first.getValue("access_token").jsonPrimitive.content
        val challenge = post("/factors/$id/challenge", JsonObject(emptyMap()), bearer)
        val code = buildJsonObject {
            put("challenge_id", challenge.getValue("id").jsonPrimitive.content)
            put("code", totp)
        }
        return session(post("/factors/$id/verify", code, bearer))
    }

    /** Keeps the session's aal; the refresh token rotates, so the caller stores the new one at once. */
    fun refresh(refreshToken: String): Session =
        session(post("/token?grant_type=refresh_token", buildJsonObject { put("refresh_token", refreshToken) }))

    private fun post(path: String, body: JsonObject, bearer: String? = null): JsonObject {
        val request =
            Request.Builder()
                .url("$url/auth/v1$path")
                .header("apikey", publishableKey)
                .apply { if (bearer != null) header("Authorization", "Bearer $bearer") }
                .post(body.toString().toRequestBody("application/json".toMediaType()))
                .build()
        http.newCall(request).execute().use { response ->
            val text = response.body.string()
            if (!response.isSuccessful) {
                val reason = gotrueReason(text)
                throw HostedError(reason ?: "http_error", response.code, reason != null)
            }
            return wire.parseToJsonElement(text).jsonObject
        }
    }

    private fun session(body: JsonObject) =
        Session(
            body.getValue("access_token").jsonPrimitive.content,
            body.getValue("refresh_token").jsonPrimitive.content,
            expiresAt(body, System.currentTimeMillis() / 1000),
            body.getValue("user").jsonObject.getValue("id").jsonPrimitive.content,
        )
}

/**
 * GoTrue's `error_code`, else `error` (null and empty count as absent, as in Python); null when the body is not
 * GoTrue's JSON.
 */
fun gotrueReason(text: String): String? = runCatching {
    val error = wire.parseToJsonElement(text).jsonObject
    listOf("error_code", "error").firstNotNullOfOrNull { key ->
        error[key]?.takeIf { it !is JsonNull }?.jsonPrimitive?.content?.takeIf { it.isNotEmpty() }
    }
}
    .getOrNull()

/** expires_in counts from now on this device's clock; expires_at is the server's clock, used only without it. */
fun expiresAt(body: JsonObject, now: Long): Long =
    body["expires_in"]?.jsonPrimitive?.long?.let { now + it } ?: body.getValue("expires_at").jsonPrimitive.long
