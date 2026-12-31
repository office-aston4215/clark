package com.aston4215.clark.state

import com.aston4215.clark.Home
import com.aston4215.clark.Place
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class PlacesTest {
    private val office = Place("Office", 37.5, 127.0, 300.0)
    private val desk = Place("Desk", 37.5, 127.0, 100.0)
    private val gym = Place("Gym", 37.6, 127.1, 150.0)

    @Test
    fun smallestRadiusWins() {
        assertEquals("Desk", current(setOf("Office", "Desk"), listOf(office, desk, gym)))
        assertEquals("Office", current(setOf("Office"), listOf(office, desk, gym)))
        assertEquals("Gym", current(setOf("Office", "Gym"), listOf(office, desk, gym))) // 150 < 300
    }

    @Test
    fun noPlaceIsEmpty() {
        assertEquals("", current(emptySet(), listOf(office, desk)))
        assertEquals("", current(setOf("Gone"), listOf(office))) // a name that is no longer a place
        assertEquals("", current(setOf("Office"), emptyList()))
    }

    @Test
    fun placesChangeReregisters() {
        val home = Home(37.0, 127.0, 150.0)
        val registered = Fences(home, listOf(office))
        assertFalse(stale(true, registered, Fences(home, listOf(office))))
        assertTrue(stale(true, registered, Fences(home, listOf(office, gym)))) // one more place
        assertTrue(
            stale(true, registered, Fences(home, listOf(office.copy(radiusM = 200.0))))
        ) // a moved or resized one
        assertTrue(stale(true, registered, Fences(home, emptyList()))) // the last place removed
        assertTrue(stale(false, registered, registered)) // after boot or failed()
        assertTrue(stale(true, null, registered)) // nothing registered in this process yet
    }

    @Test
    fun removingThePlaceThePhoneIsInReportsTheNextOneOrNone() {
        assertEquals(
            "",
            afterEdit(setOf("Office"), listOf(office), emptyList()),
        ) // the last place, home may still be set
        assertEquals(
            "Desk",
            afterEdit(setOf("Office", "Desk"), listOf(office, gym), listOf(office, desk.copy(radiusM = 50.0))),
        ) // a smaller one appears
        assertEquals("Office", afterEdit(setOf("Office", "Desk"), listOf(office, desk), listOf(office, gym)))
        assertEquals(
            null,
            afterEdit(setOf("Office"), listOf(office, gym), listOf(office)),
        ) // not inside the removed one
        assertEquals(
            null,
            afterEdit(setOf("Office"), emptyList(), listOf(office)),
        ) // the first places: the events report
    }

    @Test
    fun aFenceIdNamesItsPlace() {
        assertEquals("place:Office", placeId("Office"))
        assertEquals("Office", placeName("place:Office"))
        assertEquals(null, placeName("home"))
    }
}
