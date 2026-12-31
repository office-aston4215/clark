package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlin.test.assertTrue
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject

@OptIn(ExperimentalCoroutinesApi::class)
class DevicesTest {
    private fun obj(text: String) = Json.parseToJsonElement(text).jsonObject

    @Test
    fun aDeviceIsDrawnAsWhatItIs() {
        assertEquals(Body.Phone, body(obj("""{"platform":"android","battery":80}""")))
        assertEquals(Body.Laptop, body(obj("""{"platform":"windows","battery":80}""")))
        assertEquals(Body.Monitor, body(obj("""{"platform":"windows","battery":null}""")))
    }

    @Test
    fun theWatchIsAWatch() {
        val d =
            obj(
                """{"platform":"wear","battery":80,"connected":true,"worn":true,"front":"x","input_at":"2026-12-20T05:00:00Z","state":[],"capabilities":["voice","location","health"]}"""
            )
        assertEquals(Body.Watch, body(d))
        assertTrue(facts(d).contains("Worn" to "Yes"))
        assertEquals(emptySet(), facts(d).toMap().keys intersect setOf("Active app", "Last input")) // a computer's
        assertTrue(facts(JsonObject(d + args("worn" to false))).contains("Worn" to "No"))
        assertTrue("Worn" !in facts(JsonObject(d - "worn")).toMap()) // it never said
        assertEquals(listOf("Device Use", "Push notifications", "Location"), can(d).map { it.first })
        val s = """"session":{"id":"s","goal":"Start a walk","agent":"Clark","started_at":"2026-12-20T05:00:00Z"}"""
        assertEquals(
            "Clark · 2 min. Touch the watch to take it back.",
            faceLines(obj("""{"connected":true,"platform":"wear",$s}"""), "2026-12-20T05:02:00Z").second,
        )
        assertEquals(listOf("Android", "Watch", "Windows"), listOf("android", "wear", "windows").map(::platformWord))
    }

    @Test
    fun healthDataCanAlwaysBeDeleted() {
        val (pc, phone, watch) = listOf("windows", "android", "wear").map { obj("""{"platform":"$it"}""") }
        assertEquals(
            listOf(false, true, true),
            listOf(pc, phone, watch).map { showsHealth(it, listOf(pc, phone, watch)) },
        )
        assertTrue(showsHealth(pc, listOf(pc))) // the phone and the watch were removed, their numbers stay
    }

    @Test
    fun theStateIsWhatWasReported() {
        val run = """"session":{"id":"s","goal":"Export","agent":"Research","started_at":"2026-12-20T05:00:00Z"}"""
        assertEquals("Clark is using it", stateWord(obj("""{"connected":true,"screen":"locked",$run}""")))
        assertEquals("Locked", stateWord(obj("""{"connected":true,"screen":"locked","session":null}""")))
        assertEquals("Online", stateWord(obj("""{"connected":true,"screen":null,"session":null}""")))
        assertEquals("Offline", stateWord(obj("""{"connected":false,"screen":"on","session":null}""")))
        assertEquals("Unknown", screenWord(obj("""{"screen":null}""")))
    }

    @Test
    fun aSessionSaysWhatBecameOfIt() {
        assertEquals("Running", outcomeWord(obj("""{"ended_at":null,"outcome":null}""")))
        assertEquals("Stopped", outcomeWord(obj("""{"ended_at":"x","outcome":"stopped"}""")))
        assertEquals("A call or an alarm was on the watch", outcomeWord(obj("""{"ended_at":"x","outcome":"busy"}""")))
        assertEquals("Taken back by you", outcomeWord(obj("""{"ended_at":"x","outcome":"taken_back"}""")))
        assertEquals("4 min", spent("2026-12-20T05:00:00Z", "2026-12-20T05:04:50Z"))
        assertEquals("1 h 5 min", spent("2026-12-20T05:00:00Z", "2026-12-20T06:05:00Z"))
        assertEquals("Under 1 min", spent("2026-12-20T05:00:00Z", "2026-12-20T05:00:20Z"))
    }

    @Test
    fun theScreenTellsHowToTakeItBack() {
        val s = """"session":{"id":"s","goal":"Export","agent":"Research","started_at":"2026-12-20T05:00:00Z"}"""
        val now = "2026-12-20T05:04:00Z"
        assertEquals(
            "Export" to "Research · 4 min. Press Copilot to take it back.",
            faceLines(obj("""{"connected":true,"platform":"windows",$s}"""), now),
        )
        assertEquals(
            "Export" to "Research · 4 min. Press the side key to take it back.",
            faceLines(obj("""{"connected":true,"platform":"android",$s}"""), now),
        )
        assertEquals(
            "Nothing yet" to "",
            faceLines(obj("""{"connected":true,"platform":"windows","session":null,"last":null}"""), now),
        )
    }

    @Test
    fun homeIsNoPlaceOfThatName() {
        val v =
            obj(
                """{"home":null,"places":[{"name":"Home","lat":1,"lon":2,"radius_m":80}],"devices":[{"name":"P","connected":true,"state":["at_home"],"place":null}]}"""
            )
        val (home, named) = spots(v)
        assertTrue(home.home && !named.home)
        assertEquals(listOf("P") to emptyList<String>(), whoIsAt(v, home) to whoIsAt(v, named))
    }

    @Test
    fun whereAPhoneIsShowsOnlyWhatItSaid() {
        fun phone(more: String) =
            obj(
                """{"name":"P","platform":"android","connected":true,"state":[],"capabilities":["voice","location"],$more}"""
            )
        fun location(d: JsonObject) = can(d).toMap()["Location"]
        assertEquals("On", location(phone(""""place":null""")))
        assertTrue(facts(phone(""""place":"Gym"""")).contains("Place" to "Gym"))
        assertEquals(
            "Off",
            location(
                obj("""{"platform":"android","connected":true,"state":[],"capabilities":["voice"],"place":null}""")
            ),
        )
        val gym = Spot("Gym", obj("{}"))
        assertEquals("P is here", hereWord(obj("""{"devices":[${phone(""""place":"Gym"""")}]}"""), gym))
        assertEquals("No device is here", hereWord(obj("""{"devices":[${phone(""""place":null""")}]}"""), gym))
        assertEquals("Not known who is here", hereWord(obj("""{"devices":[]}"""), gym))
    }

    @Test
    fun namesReadAsWords() {
        assertEquals("No agent", namesWord(emptyList()))
        assertEquals("Clark, Files and Research", namesWord(listOf("Clark", "Files", "Research")))
    }

    @Test
    fun networksHaveNames() =
        assertEquals(
            listOf("Wi-Fi", "Ethernet", "Bluetooth", "No network"),
            listOf("wifi", "ethernet", "bluetooth", "none").map(::networkWord),
        )

    @Test
    fun aPositionKeepsItsFiveDecimals() =
        assertEquals(listOf("37.39120", "-0.00005", "127.00000"), listOf(37.3912, -0.00005, 127.0).map(::degrees))

    @Test
    fun aSiteIsAHostWhateverWasPasted() {
        assertEquals(
            listOf("netflix.com", "www.netflix.com", "a.example.co.kr", "example.com"),
            listOf(
                    " Netflix.com ",
                    "https://www.netflix.com/login?x=1",
                    "http://me@a.example.co.kr:8080",
                    "example.com.",
                )
                .map(::hostOf),
        )
        for (bad in listOf("", "netflix", "a.com,b.com", "two words.com", "https://")) assertNull(hostOf(bad), bad)
        assertEquals(listOf("excel.exe", null, null), listOf(" excel.exe", "two words", "-x").map(::appOf))
    }

    @Test
    fun aCredentialNamesItself() {
        fun name(site: String?, app: String?, vararg taken: String) =
            credentialName(listOfNotNull(site), listOfNotNull(app), taken.toList())
        assertEquals("netflix", name("www.netflix.com", "x.exe"))
        assertEquals("portal-kaist", name("portal.kaist.ac.kr", null))
        assertEquals("coupang", name(null, "com.coupang.mobile"))
        assertEquals("excel-3", name(null, "Excel.exe", "excel", "excel-2"))
        for (n in listOf(name("-.com", null), name(null, null), name(null, "A".repeat(90), "a".repeat(60)))) assertTrue(
            CREDENTIAL.matches(n),
            n,
        )
    }

    @Test
    fun aCredentialAndARecipeReadAsALine() {
        assertEquals(
            "Restricted to the Coupang app and coupang.com · one-time code · used by Clark",
            credentialLine(
                obj("""{"apps":["Coupang"],"sites":["coupang.com"],"parts":["user","totp"],"agents":["Clark"]}""")
            ),
        )
        assertEquals("Not bound to an app or a site · no agent has access", credentialLine(obj("{}")))
        assertEquals("Company vpn", credentialTitle("company-vpn"))
        val r = """"app":"excel.exe","platform":"windows""""
        assertEquals("Excel on Windows · not used yet", recipeLine(obj("{$r}")))
        assertTrue(
            recipeLine(obj("""{$r,"used":4,"used_at":"2026-12-01T00:00:00Z"}"""))
                .startsWith("Excel on Windows · used 4 times, last ")
        )
        assertTrue(
            recipeLine(obj("""{$r,"used_at":"2026-12-01T00:00:00Z"}""")).contains("· last used ")
        ) // older server
    }

    @Test
    fun aSessionReadsAsALine() {
        val s = """"started_at":"2026-12-20T05:00:00Z","ended_at":"2026-12-20T05:08:00Z","agent":"Research""""
        assertTrue(sessionLine(obj("""{$s,"outcome":"done"}""")).startsWith("8 min · Research · "))
        assertTrue(sessionLine(obj("""{$s,"outcome":"taken_back"}""")).startsWith("Taken back by you after 8 min · "))
    }

    @Test
    fun whatIsTypedInAListIsNotLostNorAddedWrong() {
        val sites = Entries(listOf("a.com"), ::hostOf)
        sites.type("https://b.com/x")
        assertTrue(sites.add())
        assertEquals(listOf("a.com", "b.com") to "", sites.all to sites.typed)
        sites.type("no host")
        assertTrue(!sites.add() && sites.wrong)
        sites.type("a.com")
        assertTrue(sites.add() && sites.add()) // there already, and nothing typed
        sites.remove("a.com")
        assertEquals(listOf("b.com"), sites.all)
    }

    private fun TestScope.connected(c: FakeConnector) =
        UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also {
            it.start()
            runCurrent()
            c.receive("""{"type":"welcome","seal_key":"k"}""")
            runCurrent()
        }

    private fun TestScope.answer(c: FakeConnector, ok: Boolean, data: String = "{}") {
        c.receive(
            """{"type":"result","request":"${(c.lastApp() as Call).request}","ok":$ok,"code":${if (ok) "null" else "\"refused\""},"message":${if (ok) "null" else "\"No.\""},"data":$data}"""
        )
        runCurrent()
    }

    @Test
    fun aRefusedStopIsNotStillStopping() = runTest {
        val c = FakeConnector()
        val client = connected(c)
        val page = DevicePage(client, OpRunner(client, backgroundScope), null)
        page.stop("a")
        runCurrent()
        assertTrue(page.stopping("a"))
        answer(c, ok = false)
        assertEquals(false to "No.", page.stopping("a") to page.ops.problem)
        page.stop("a")
        runCurrent()
        answer(c, ok = true)
        assertTrue(page.stopping("a")) // asked: it goes with its row
    }

    @Test
    fun sessionsComeByPageAndAFailedPageLosesNothing() = runTest {
        val c = FakeConnector()
        val pages = SessionPages(connected(c), "d")
        fun load(older: Boolean) {
            backgroundScope.launch { pages.load(older) }
            runCurrent()
        }
        fun page(from: Int, n: Int) =
            (from until from + n).joinToString(",", """{"total":60,"week":3,"sessions":[""", "]}") {
                """{"id":"$it","started_at":"t$it"}"""
            }
        load(older = false)
        val size = (c.lastApp() as Call).args.int("limit")
        answer(c, ok = true, page(0, size))
        assertEquals(listOf<Any?>(size, 60, 3, true), listOf(pages.rows?.size, pages.total, pages.week, pages.more))
        load(older = true)
        assertEquals("t${size - 1}", (c.lastApp() as Call).args.str("before"))
        answer(c, ok = false)
        assertEquals(size to "No.", pages.rows?.size to pages.failed)
        load(older = true)
        answer(c, ok = true, page(size - 1, 2)) // one of them is shown already
        assertEquals(listOf<Any?>(size + 1, false, null), listOf(pages.rows?.size, pages.more, pages.failed))
    }
}
