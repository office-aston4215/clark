package com.aston4215.clark

import android.service.quicksettings.Tile
import android.service.quicksettings.TileService
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.signedIn
import com.aston4215.clark.notify.Notifications
import java.time.Instant

/**
 * The quick settings tile for the emergency stop: on only while the server says so. A tap sends the opposite through
 * the shared outbox, with its own time (`at`), and starts the link service so the queue goes out; until the link has it
 * the tile says "Stopping…". When the state is not known it sends `set = true`: a stop never fails to start because of
 * a missing state. Signed out nothing can be sent, and the tile takes no tap.
 */
class StopTileService : TileService() {
    override fun onStartListening() = draw()

    override fun onClick() {
        val set = Notifications.stopKnown(this) != true
        val at = Instant.now().toString() // the tap's own time, even when the unlock takes a while
        val send = {
            Outbox.open(this).send { seq -> EmergencyStop(seq, set, at) }
            LinkService.startIfSignedIn(this)
            draw()
        }
        if (set) send() else unlockAndRun(send) // clearing the stop needs an unlocked phone; setting it never does
    }

    /** Board A-34: "Clark stop" over what is known. */
    private fun draw() {
        val tile = qsTile ?: return
        val (state, line) = tileFace(signedIn(), Notifications.stopKnown(this), Outbox.open(this).stopQueued())
        tile.state = state
        tile.label = getString(R.string.tile_label)
        tile.subtitle = getString(line)
        tile.updateTile()
    }
}

/**
 * The tile's state and the line under its name. [known]: what the server last said; [queued]: a tap it does not have
 * yet.
 */
internal fun tileFace(signedIn: Boolean, known: Boolean?, queued: Boolean?): Pair<Int, Int> =
    when {
        !signedIn -> Tile.STATE_UNAVAILABLE to R.string.tile_signed_out
        queued != null -> Tile.STATE_ACTIVE to if (queued) R.string.tile_stopping else R.string.tile_clearing
        known == null -> Tile.STATE_INACTIVE to R.string.tile_unknown
        known -> Tile.STATE_ACTIVE to R.string.tile_on
        else -> Tile.STATE_INACTIVE to R.string.tile_off
    }
