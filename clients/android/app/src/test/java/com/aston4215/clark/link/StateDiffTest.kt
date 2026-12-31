package com.aston4215.clark.link

import com.aston4215.clark.Fcm
import com.aston4215.clark.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class StateDiffTest {
    @Test
    fun onlyTheFieldsThatChangedAreSent() {
        val current = State(screenOn = true, locked = false, earphones = false)
        assertEquals(State(locked = true), changed(current, State(screenOn = true, locked = true, earphones = false)))
        assertEquals(State(atHome = true), changed(current, State(atHome = true))) // null is "not known", never sent
        assertEquals(State(control = true), changed(current, State(control = true)))
        assertNull(changed(current.copy(control = true), State(control = true)))
        assertEquals(State(unlock = "paused"), changed(current.copy(unlock = "ready"), State(unlock = "paused")))
        val outbox = Outbox().apply { update(State(unlock = "ready")) }
        assertEquals(State(unlock = "ready"), outbox.connected {}) // in the whole state too
        assertEquals(State(worn = true), Outbox().apply { update(State(worn = true)) }.connected {})
        val live = State(network = "wifi", battery = 80, foregroundApp = "com.a", lastInputAt = "2026-12-12T08:00:00Z")
        assertEquals(
            State(battery = 79, foregroundApp = "com.b"),
            changed(live, State(network = "wifi", battery = 79, foregroundApp = "com.b")),
        )
        assertEquals(State(network = "none"), changed(live, State(network = "none")))
        assertEquals(State(worn = false), changed(State(worn = true, battery = 5), State(worn = false, battery = 5)))
        assertNull(changed(live, live))
        assertNull(changed(current, State(screenOn = true)))
        assertNull(changed(current, State()))
    }

    @Test
    fun whileConnectedEachChangeIsSentOnceAndADropMakesTheNextConnectionSendTheWholeState() {
        val outbox = Outbox()
        var wakes = 0
        outbox.update(State(screenOn = true, locked = true))
        assertNull(outbox.takeDirty()) // disconnected: nothing is kept for later, the full state covers it
        assertEquals(State(screenOn = true, locked = true), outbox.connected { wakes++ })
        outbox.update(State(screenOn = true, locked = false)) // screen_on unchanged: not sent
        outbox.update(State(earphones = true))
        assertEquals(2, wakes)
        assertEquals(State(locked = false, earphones = true), outbox.takeDirty())
        assertNull(outbox.takeDirty())
        outbox.disconnected()
        outbox.update(State(atHome = false))
        assertEquals(State(screenOn = true, locked = false, earphones = true, atHome = false), outbox.connected {})
    }

    @Test
    fun fcmTokensAreKeptAcrossDropsUntilSent() {
        val outbox = Outbox()
        outbox.send(Fcm("token-1"))
        outbox.send(Fcm("token-2"))
        outbox.connected {}
        assertEquals(Fcm("token-1"), outbox.peek())
        outbox.disconnected() // dropped before it was sent
        outbox.connected {}
        assertEquals(Fcm("token-1"), outbox.peek())
        outbox.sent()
        assertEquals(Fcm("token-2"), outbox.peek())
    }
}
