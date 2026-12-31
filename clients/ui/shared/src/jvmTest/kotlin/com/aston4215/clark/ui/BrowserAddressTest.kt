package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals

class BrowserAddressTest {
    @Test
    fun whatIsTypedIsAnAddress() {
        for ((typed, address) in
            listOf(
                " example.com " to "https://example.com",
                "http://a.b/c" to "http://a.b/c",
                "localhost:8000/x" to "http://localhost:8000/x",
                "D:\\내 보고\\a#1.html" to "file:///D:/내%20보고/a%231.html",
                "javascript:alert(1)" to "https://javascript:alert(1)",
                "" to "",
            )) assertEquals(address, webAddress(typed))
    }

    @Test
    fun theFieldShowsAFilesNameAndASiteWithoutItsScheme() {
        assertEquals("보고 1.html", shownAddress("file:///D:/r/%EB%B3%B4%EA%B3%A0%201.html"))
        assertEquals("login.example.com", shownAddress("https://login.example.com/"))
        assertEquals("a%zz.html", shownAddress("file:///a%zz.html"))
    }

    @Test
    fun theBrowserTakesNoLayerOfTheAurora() =
        assertEquals(listOf(0f, 1f, 2f, 3f, 3.5f, 4f, 5f), Page.entries.map { Page.depth(it.ordinal.toFloat()) })
}
