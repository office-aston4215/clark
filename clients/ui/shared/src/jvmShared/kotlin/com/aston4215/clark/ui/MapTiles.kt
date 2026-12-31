package com.aston4215.clark.ui

import java.io.File
import java.io.IOException
import java.util.concurrent.TimeUnit
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine
import okhttp3.Cache
import okhttp3.Call
import okhttp3.Callback
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.Response

/**
 * OpenStreetMap's tile server under its policy (operations.osmfoundation.org/policies/tiles, read 2026-12-26): its
 * HTTPS address, a User-Agent that names the app, no Referer, and a disk cache that follows the server's headers. The
 * cache is in the temporary folder, which on Android is the app's own cache.
 */
class MapTiles(
    private val base: String = "https://tile.openstreetmap.org",
    cache: File = File(System.getProperty("java.io.tmpdir"), "clark-map"),
) {
    private val http =
        OkHttpClient.Builder().cache(Cache(cache, 64L * 1024 * 1024)).callTimeout(20, TimeUnit.SECONDS).build()

    suspend fun get(t: Tile): ByteArray? = suspendCancellableCoroutine { waiting ->
        val call =
            http.newCall(
                Request.Builder()
                    .url("$base/${t.z}/${t.x}/${t.y}.png")
                    .header("User-Agent", "ClarkAssistant/1.0")
                    .build()
            )
        waiting.invokeOnCancellation { call.cancel() }
        call.enqueue(
            object : Callback {
                override fun onFailure(call: Call, e: IOException) = waiting.resume(null)

                override fun onResponse(call: Call, response: Response) =
                    waiting.resume(
                        response.use { r ->
                            if (r.isSuccessful)
                                try {
                                    r.body.bytes()
                                } catch (_: IOException) {
                                    null
                                }
                            else null
                        }
                    )
            }
        )
    }
}

private val osm by lazy { MapTiles() }

actual suspend fun mapTile(tile: Tile): ByteArray? = osm.get(tile)
