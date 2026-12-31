package com.aston4215.clark

import android.service.quicksettings.Tile
import org.junit.Assert.assertEquals
import org.junit.Test

class StopTileTest {
    @Test
    fun theTileSaysOnOnlyWhenItIsConfirmed() {
        assertEquals(
            Tile.STATE_UNAVAILABLE to R.string.tile_signed_out,
            tileFace(signedIn = false, known = true, queued = null),
        )
        assertEquals(
            Tile.STATE_ACTIVE to R.string.tile_stopping,
            tileFace(signedIn = true, known = false, queued = true),
        )
        assertEquals(
            Tile.STATE_ACTIVE to R.string.tile_clearing,
            tileFace(signedIn = true, known = true, queued = false),
        )
        assertEquals(Tile.STATE_ACTIVE to R.string.tile_on, tileFace(signedIn = true, known = true, queued = null))
        assertEquals(Tile.STATE_INACTIVE to R.string.tile_off, tileFace(signedIn = true, known = false, queued = null))
        assertEquals(
            Tile.STATE_INACTIVE to R.string.tile_unknown,
            tileFace(signedIn = true, known = null, queued = null),
        ) // still takes a tap
    }
}
