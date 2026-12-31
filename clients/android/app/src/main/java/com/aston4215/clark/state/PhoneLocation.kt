package com.aston4215.clark.state

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import com.aston4215.clark.Location
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.android.gms.tasks.CancellationTokenSource
import java.time.Instant
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit

class Fix(val lat: Double, val lon: Double, val accuracyM: Double, val timeMs: Long)

/** The phone's position on request. Coordinates are personal data: never logged, only sent in the answer. */
object PhoneLocation {
    const val OFF = "Location permission is off on this device."
    const val NO_FIX = "No location fix."
    private const val WAIT_SECONDS = 20L // under device-link's 30 s ask

    fun answer(seq: Int, request: String, permitted: Boolean, fix: Fix?): Location =
        when {
            !permitted -> Location(seq, request, null, null, null, null, OFF)
            fix == null -> Location(seq, request, null, null, null, null, NO_FIX)
            else ->
                Location(
                    seq,
                    request,
                    fix.lat,
                    fix.lon,
                    fix.accuracyM,
                    Instant.ofEpochMilli(fix.timeMs).toString(),
                    null,
                )
        }

    /** "Location all the time", as the geofences need too: the service runs in the background. */
    fun permitted(context: Context): Boolean =
        listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_BACKGROUND_LOCATION).all {
            context.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
        }

    /** (the fix or null, permitted). */
    @SuppressLint("MissingPermission") // checked first
    fun fix(context: Context): Pair<Fix?, Boolean> {
        if (!permitted(context)) return null to false
        val cancel = CancellationTokenSource()
        val done = CountDownLatch(1)
        var found: android.location.Location? = null
        try {
            LocationServices.getFusedLocationProviderClient(context)
                .getCurrentLocation(Priority.PRIORITY_HIGH_ACCURACY, cancel.token)
                .addOnCompleteListener { task ->
                    found = task.takeIf { it.isSuccessful }?.result
                    done.countDown()
                }
            if (!done.await(WAIT_SECONDS, TimeUnit.SECONDS)) cancel.cancel()
        } catch (e: SecurityException) {
            return null to false
        }
        return found?.let { Fix(it.latitude, it.longitude, it.accuracy.toDouble(), it.time) } to true
    }
}
