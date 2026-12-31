package com.aston4215.clark.state

import android.annotation.SuppressLint
import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.util.Log
import com.aston4215.clark.Home
import com.aston4215.clark.Place
import com.aston4215.clark.State
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.notify.Notifications
import com.aston4215.clark.wire
import com.google.android.gms.common.api.ApiException
import com.google.android.gms.location.Geofence
import com.google.android.gms.location.GeofenceStatusCodes
import com.google.android.gms.location.GeofencingEvent
import com.google.android.gms.location.GeofencingRequest
import com.google.android.gms.location.LocationServices
import java.io.File
import kotlinx.serialization.Serializable

/** What the phone registers: the home fence and one fence per named place (`notify.home`, `notify.places`). */
data class Fences(val home: Home?, val places: List<Place>)

/**
 * Whether `wanted` must be registered: the last try failed, nothing is registered yet in this process, or it differs.
 */
fun stale(ok: Boolean, registered: Fences?, wanted: Fences): Boolean = !ok || registered != wanted

fun placeId(name: String) = "place:$name"

/** The place a geofence request id names; null for any other id (home). */
fun placeName(id: String): String? = id.removePrefix("place:").takeIf { it != id }

/** The place the phone is in: of the places it is `inside`, the one with the smallest radius; "" when in none. */
fun current(inside: Set<String>, places: List<Place>): String =
    places.filter { it.name in inside }.minByOrNull { it.radiusM }?.name ?: ""

/**
 * The `place` to report after the place list changed from `old` to `new`, or null when the phone's place is the same.
 */
fun afterEdit(inside: Set<String>, old: List<Place>, new: List<Place>): String? {
    if (old.isEmpty()) return null // nothing was reported from these: the first events do
    return current(inside, new).takeIf { it != current(inside, old) }
}

/** The places and the inside set, kept in a file so a receiver started in a fresh process still knows the radii. */
@Serializable private class SavedPlaces(val places: List<Place> = emptyList(), val inside: Set<String> = emptySet())

/**
 * The home geofence from `notify.home` (D-BD) reporting `at_home`, and one geofence per named place from
 * `notify.places` (request id `place:<name>`) reporting `place`. Both stay unknown (null) until the first event.
 * Registered once per process, because a reboot drops geofences, and again whenever either changes or the last
 * registration failed. Android allows 100 geofences per app; `ui-api` refuses a place beyond that. Coordinates never
 * reach a log.
 */
object HomeFence {
    private const val TAG = "clark.home"
    const val HOME = "home"
    private var registered: Fences? = null
    private var ok = false
    private var denied: Fences? = null // what was last refused for lack of the location permission

    @Synchronized
    @SuppressLint("MissingPermission") // checked just before: "Location all the time" on the sign-in screen
    fun apply(context: Context, home: Home?, places: List<Place>) {
        val wanted = Fences(home, places)
        if (!stale(ok, registered, wanted)) return
        val client = LocationServices.getGeofencingClient(context)
        registered = wanted
        ok = true
        val fences = fences(wanted)
        val saved = load(context)
        // A removed place the phone was inside: the server must not keep it (the next place it is inside is reported).
        afterEdit(saved.inside, saved.places, places)?.let { Outbox.open(context).update(State(place = it)) }
        val inside = saved.inside.intersect(places.map { it.name }.toSet()) // kept until the initial events correct it
        if (fences.isEmpty()) {
            client.removeGeofences(events(context))
            save(context, SavedPlaces())
            return
        }
        if (!PhoneLocation.permitted(context)) {
            if (denied != wanted)
                Log.w(TAG, "location all the time is not allowed; at_home and place stay unknown") // once per change
            denied = wanted
            ok = false
            return
        }
        save(context, SavedPlaces(places, inside))
        val request =
            GeofencingRequest.Builder()
                // Where the phone is now, right away: enter when inside, exit when outside.
                .setInitialTrigger(GeofencingRequest.INITIAL_TRIGGER_ENTER or GeofencingRequest.INITIAL_TRIGGER_EXIT)
                .addGeofences(fences)
                .build()
        // Every earlier registration goes first, so a place removed since (even in an earlier process) stops reporting.
        client.removeGeofences(events(context)).addOnCompleteListener {
            client
                .addGeofences(request, events(context))
                .addOnSuccessListener {
                    Notifications.placesOff(context, false)
                }
                .addOnFailureListener {
                    runCatching { Notifications.placesOff(context, true) }
                    // Only the status, never a coordinate. `ui-api` keeps home plus places within Android's 100.
                    val why =
                        (it as? ApiException)?.statusCode?.let(GeofenceStatusCodes::getStatusCodeString)
                            ?: it::class.simpleName
                    Log.w(TAG, "the geofences were not registered: $why")
                    failed()
                }
        }
    }

    private fun fences(wanted: Fences): List<Geofence> =
        listOfNotNull(wanted.home?.let { fence(HOME, it.lat, it.lon, it.radiusM) }) +
            wanted.places.map { fence(placeId(it.name), it.lat, it.lon, it.radiusM) }

    private fun fence(id: String, lat: Double, lon: Double, radiusM: Double) =
        Geofence.Builder()
            .setRequestId(id)
            .setCircularRegion(lat, lon, radiusM.toFloat())
            .setExpirationDuration(Geofence.NEVER_EXPIRE)
            .setTransitionTypes(Geofence.GEOFENCE_TRANSITION_ENTER or Geofence.GEOFENCE_TRANSITION_EXIT)
            .build()

    /** Signed out: no more enter/exit events; a later sign-in registers again. */
    @Synchronized
    fun clear(context: Context) {
        registered = null
        ok = false
        LocationServices.getGeofencingClient(context).removeGeofences(events(context))
        file(context).delete()
    }

    /** The next notify registers again (also after GEOFENCE_NOT_AVAILABLE, which drops the geofence). */
    @Synchronized
    fun failed() {
        ok = false
    }

    /** An event of these fences: the new `place` when any of them is a place, else null. */
    @Synchronized
    fun moved(context: Context, ids: List<String>, entered: Boolean): String? {
        val names = ids.mapNotNull(::placeName)
        if (names.isEmpty()) return null
        val saved = load(context)
        val inside = if (entered) saved.inside + names else saved.inside - names.toSet()
        save(context, SavedPlaces(saved.places, inside))
        return current(inside, saved.places)
    }

    private fun file(context: Context) =
        File(context.applicationContext.noBackupFilesDir, "places.json") // not in a backup

    private fun load(context: Context): SavedPlaces = runCatching {
        wire.decodeFromString(SavedPlaces.serializer(), file(context).readText())
    }
        .getOrDefault(SavedPlaces())

    private fun save(context: Context, saved: SavedPlaces) {
        runCatching { file(context).writeText(wire.encodeToString(SavedPlaces.serializer(), saved)) }
            .onFailure { Log.w(TAG, "the places were not saved: ${it::class.simpleName}") }
    }

    private fun events(context: Context) =
        PendingIntent.getBroadcast(
            context,
            0,
            Intent(context, HomeFenceReceiver::class.java),
            PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_MUTABLE,
        ) // mutable: Play services adds the event
}

class HomeFenceReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        val event = GeofencingEvent.fromIntent(intent) ?: return
        if (event.hasError()) {
            Log.w("clark.home", "geofence error: ${GeofenceStatusCodes.getStatusCodeString(event.errorCode)}")
            HomeFence.failed()
            return
        }
        val entered =
            when (event.geofenceTransition) {
                Geofence.GEOFENCE_TRANSITION_ENTER -> true
                Geofence.GEOFENCE_TRANSITION_EXIT -> false
                else -> return
            }
        val ids = event.triggeringGeofences.orEmpty().map { it.requestId }
        Outbox.open(context)
            .update(
                State(atHome = entered.takeIf { HomeFence.HOME in ids }, place = HomeFence.moved(context, ids, entered))
            )
        // A geofence event may start the service (an FGS start exemption), e.g. when the process was gone.
        LinkService.startIfSignedIn(context)
    }
}
