package com.aston4215.clark.link

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class MainPcTest {
    @Test
    fun aPairingLinkIsTakenOnlyWhole() {
        val link = pairLink("Clark.example.org", "482913")
        assertEquals("clark.example.org" to "482913", link?.host to link?.code)
        assertEquals("clark.example.org/abcdefghij", pairLink("clark.example.org/abcdefghij", "482913")?.host)
        assertNull(pairLink(null, "482913"))
        assertNull(pairLink("clark.example.org", null))
        assertNull(pairLink("http://clark.example.org", "482913"))
        assertNull(pairLink("clark.example.org@evil.example", "482913"))
        assertNull(pairLink("clark.example.org", "48291"))
        assertNull(pairLink("clark.example.org", "48291x"))
    }
}
