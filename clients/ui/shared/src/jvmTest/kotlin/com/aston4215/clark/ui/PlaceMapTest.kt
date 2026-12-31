package com.aston4215.clark.ui

import com.sun.net.httpserver.HttpServer
import java.net.InetSocketAddress
import java.nio.file.Files
import kotlin.math.abs
import kotlin.test.Test
import kotlin.test.assertContentEquals
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.runBlocking

class PlaceMapTest {
    private val home = Spotted(37.3912, 127.1104)

    private fun close(a: Double, b: Double, by: Double) = assertTrue(abs(a - b) <= by, "$a is not $b")

    @Test
    fun aPointOfTheMapIsThePlaceItIsDrawnAt() {
        val view = viewOf(home, 16.0)
        assertEquals(home, view.at(0.0, 0.0))
        for (spot in listOf(Spotted(37.4012, 127.1086), Spotted(-33.86, 151.21), Spotted(64.14, -21.94))) {
            val (x, y) = view.off(spot)
            val back = view.at(x, y)
            close(back.lat, spot.lat, 1e-5)
            close(back.lon, spot.lon, 1e-5)
        }
        assertTrue(view.at(0.0, -100.0).lat > home.lat) // north is up
        assertTrue(view.at(100.0, 0.0).lon > home.lon)
    }

    @Test
    fun theTileOfAPlaceIsTheServersOwn() {
        // the slippy map's published example formula at zoom 16: x = floor((lon + 180) / 360 * 2^16)
        assertEquals(listOf(Tile(16, 55907, 25419)), viewOf(home, 16.0).tiles(16, 1.0, 1.0))
        val far = MapView(0.0, 0.0, ZOOM_FAR).tiles(3, 5000.0, 5000.0)
        assertTrue(far.all { it.x in 0..7 && it.y in 0..7 } && far.size == 64) // none past the edge of the world
    }

    @Test
    fun zoomingKeepsWhatIsUnderThePointer() {
        val view = viewOf(home, 15.0)
        val under = view.at(120.0, -80.0)
        val near = view.zoomed(2.0, 120.0, -80.0)
        assertEquals(17.0, near.zoom)
        close(near.at(120.0, -80.0).lat, under.lat, 1e-5)
        close(near.at(120.0, -80.0).lon, under.lon, 1e-5)
        assertEquals(ZOOM_NEAR, view.zoomed(40.0).zoom)
    }

    @Test
    fun aRadiusIsAsLongAsTheGroundUnderIt() {
        val view = viewOf(home, 16.0)
        val north = Spotted(home.lat + 150 / 111_195.0, home.lon) // 150 m
        close(view.long(150.0, home.lat), -view.off(north).second, 0.5)
    }

    @Test
    fun aTileNamesTheAppAndIsAskedForOnce() = runBlocking {
        val asked = mutableListOf<Pair<String, Map<String, List<String>>>>()
        val server =
            HttpServer.create(InetSocketAddress("127.0.0.1", 0), 0).apply {
                createContext("/") { x ->
                    synchronized(asked) { asked += x.requestURI.path to x.requestHeaders.toMap() }
                    if (x.requestURI.path.startsWith("/9/")) x.sendResponseHeaders(404, -1)
                    else {
                        x.responseHeaders["Cache-Control"] = "max-age=600"
                        x.sendResponseHeaders(200, 3)
                        x.responseBody.use { it.write(byteArrayOf(1, 2, 3)) }
                    }
                    x.close()
                }
                start()
            }
        val dir = Files.createTempDirectory("tiles").toFile()
        try {
            val tiles = MapTiles("http://127.0.0.1:${server.address.port}", dir)
            repeat(2) { assertContentEquals(byteArrayOf(1, 2, 3), tiles.get(Tile(16, 5, 7))) }
            assertNull(tiles.get(Tile(9, 1, 1)))
            assertEquals(listOf("/16/5/7.png", "/9/1/1.png"), asked.map { it.first })
            assertEquals(listOf("ClarkAssistant/1.0"), asked[0].second["User-agent"])
            assertTrue(asked.none { "Referer" in it.second || "Pragma" in it.second })
        } finally {
            server.stop(0)
            dir.deleteRecursively()
        }
    }
}
