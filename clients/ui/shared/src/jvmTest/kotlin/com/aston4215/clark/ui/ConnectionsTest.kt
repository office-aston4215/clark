package com.aston4215.clark.ui

import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertNull
import kotlinx.coroutines.test.TestScope
import kotlinx.coroutines.test.advanceTimeBy
import kotlinx.coroutines.test.runCurrent
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

class ConnectionsTest {
    private val at = "2026-12-22T05:02:00Z"

    private fun server(enabled: Boolean = true, transport: String = "stdio") =
        McpServer(
            name = "echo",
            transport = transport,
            where = "npx",
            args = listOf("-y", "C:\\My Docs"),
            enabled = enabled,
            envKeys = emptyList(),
            pinned = 1,
            tools = listOf(McpTool("kept", "As accepted.")),
            testing = false,
            usedBy = emptyList(),
        )

    private fun account(checkedAt: String?, signIn: Boolean) =
        GoogleAccount(
            email = "a@x.com",
            pubsub = false,
            fcm = false,
            services = listOf("Gmail"),
            checkedAt = checkedAt,
            signIn = signIn,
            usedBy = emptyList(),
            triggers = emptyList(),
        )

    private val tested =
        jsonObject(
            """{"at":"$at","tools":[{"name":"a","state":"pinned","hash":"h1","now":"\n Reads a.\nMore."},
        {"name":"b","state":"new","hash":"h2","now":"Writes b."}]}"""
        )!!

    @Test
    fun aCommandIsReadAsItIsShown() {
        for (words in
            listOf(
                listOf("npx", "-y", "@scope/server", "C:\\My Docs\\"),
                listOf("a", "", "it's", "say \"hi\" 'now'"),
            )) assertEquals(words, commandWords(commandLine(words)))
        assertEquals("npx -y \"C:\\My Docs\"", whereOf(server()))
        assertNull(commandWords("npx \"open"))
    }

    @Test
    fun whatIsSentIsAnAddressOrACommand() {
        assertEquals("""{"http":"https://x/mcp"}""", whereArgs(true, " https://x/mcp ").toString())
        assertEquals("""{"stdio":"npx","args":["-y","s"]}""", whereArgs(false, "npx -y s").toString())
        assertNull(whereArgs(false, "  "))
    }

    @Test
    fun aServerIsWhatItsLastTestSaid() {
        assertEquals("1 tool to review", serverLook(server(), tested).word)
        assertEquals("Off", serverLook(server(enabled = false), tested).word)
        assertEquals("Not tested", serverLook(server(), null).word)
        assertEquals("Not responding", serverLook(server(), jsonObject("""{"failed":"x"}""")).word)
        assertEquals("Sign-in needed", serverLook(server(), jsonObject("""{"sign_in":"u"}""")).word)
        assertEquals("Tested ${shortWhen(at)}", serverLook(server(), jsonObject("""{"at":"$at","tools":[]}""")).word)
    }

    @Test
    fun anAccountIsWhatItsLastRefreshSaid() {
        assertEquals("Working · ${shortWhen(at)}", accountLook(account(at, false)).word)
        assertEquals("Sign in again", accountLook(account(at, true)).word)
        assertEquals("Not checked", accountLook(account(null, false)).word)
        assertEquals("Waiting for the browser", accountLook(account(at, true), waiting = true).word)
    }

    @Test
    fun anAccountOffersOnlyWhatItsMainPcNeeds() {
        fun view(more: String) = uiWire.decodeFromString<ConnectionsView>("""{"google":[],"mcp":[]$more}""")
        val older = view("") // tells neither: as before
        assertEquals(false to true, older.needsProject to older.needsPushAccount)
        val fresh = view(""","pubsub_project":"","push_ready":true""")
        assertEquals(true to false, fresh.needsProject to fresh.needsPushAccount)
        val own = view(""","pubsub_project":"my-project-1","push_ready":false""")
        assertEquals(false to true, own.needsProject to own.needsPushAccount)
    }

    @Test
    fun onlyTheToolsShownAreAccepted() {
        assertEquals("""{"b":"h2"}""", seenTools(toReview(tested)).toString())
        assertEquals(listOf(McpTool("a", "Reads a.")), acceptedTools(server(), tested))
        assertEquals(listOf(McpTool("kept", "As accepted.")), acceptedTools(server(), jsonObject("""{"failed":"x"}""")))
    }

    @Test
    fun linesThatDifferAreShownInOrderAndAsOftenAsTheyStand() {
        fun check(was: String, now: String, gone: String, came: String) =
            assertEquals(
                gone.lines().filter(String::isNotEmpty) to came.lines().filter(String::isNotEmpty),
                changedLines(was.lines(), now.lines()),
            )
        check("same\nold", "same\nnew", "old", "new")
        check("a\nb\nc", "b\nc\na", "a", "a") // moved
        check("a\nb", "a\nb\na", "", "a") // repeated
        check("a\na\nb", "a\nb", "a", "")
        check("a\nb", "a\nb", "a\nb", "a\nb") // equal: the whole of both
    }

    @Test
    fun aHugeDefinitionIsShownWholeAndNotCompared() {
        val (was, now) = List(3000) { "a$it" } to List(3000) { "b$it" }
        assertEquals(was to now, changedLines(was, now))
        assertEquals(
            listOf("a1") to listOf("x"),
            changedLines(was, was.map { if (it == "a1") "x" else it }),
        ) // the equal ends cost nothing
    }

    private fun tool(
        state: String,
        was: String,
        definition: String = """["Name: a","Description: New.","Inputs also: {}"]""",
    ) = jsonObject("""{"name":"a","state":"$state","hash":"h","now":"New.","definition":$definition,"was":$was}""")!!

    @Test
    fun aChangedToolShowsTheLinesOfItsDefinitionThatDiffer() {
        val c = changeOf(tool("changed", """["Name: a","Description: Old.","Inputs also: {}"]"""))!!
        assertEquals(listOf("Description: Old.") to listOf("Description: New."), c.gone to c.came)
        assertEquals(false, c.old)
    }

    @Test
    fun anOldPinShowsItsDescriptionAgainstTheWholeDefinition() {
        val c = changeOf(tool("changed", "\"Old.\\nMore.\""))!!
        assertEquals(
            listOf("Old.", "More.") to listOf("Name: a", "Description: New.", "Inputs also: {}"),
            c.gone to c.came,
        )
        assertEquals(true, c.old)
    }

    @Test
    fun aToolWhoseDifferenceCannotBeShownIsNotAccepted() {
        for (t in
            listOf(
                tool("changed", "null"),
                tool("changed", "[]"),
                tool("changed", "\"Old.\"", "[]"),
                tool("changed", """["Name: a"]""", "[]"),
            )) assertEquals(false, canAccept(t))
        assertEquals(true, canAccept(tool("changed", """["Name: a"]""")))
        assertEquals(true, canAccept(tool("changed", "\"\""))) // an old pin of a tool without a description
        assertEquals(true, canAccept(tool("new", "null")))
        for (none in listOf("[]", "null")) assertEquals(false, canAccept(tool("new", "null", none)))
    }

    private fun new(vararg definition: String) =
        newLines(
            JsonObject(
                mapOf("now" to JsonPrimitive("Not this."), "definition" to JsonArray(definition.map(::JsonPrimitive)))
            )
        )

    @Test
    fun aNewToolWithADescriptionOnlyShowsItWithoutLabels() {
        for (nothing in
            listOf("{}", """{"type": "object"}""", """{"properties": {}, "type": "object"}""")) assertEquals(
            listOf("Says it.", "", "Twice."),
            new("Name: a", "Description: Says it.", "Description: ", "Description: Twice.", "Inputs also: $nothing"),
        )
        assertEquals(emptyList(), new("Name: a", "Inputs also: {}"))
        assertEquals(emptyList(), new("Name: a", "Description: ", "Inputs also: {}"))
        assertNull(new())
    }

    @Test
    fun aNewToolShowsEverythingItsAcceptanceCovers() {
        val rest =
            listOf(
                "Title: A",
                "Input \"n\": {}",
                "Input \"x\", required: {}",
                "Inputs also: {\"required\": [\"x\"]}",
                "Output: {}",
                "Hints: {}",
                "Later: {}",
            )
        assertEquals(
            listOf("Description: Says it.", "Description: Twice.") + rest,
            new("Name: a", rest[0], "Description: Says it.", "Description: Twice.", *rest.drop(1).toTypedArray()),
        )
        for (line in rest) assertEquals(
            listOf("Description: Says it.", line),
            new("Name: a", "Description: Says it.", line, "Inputs also: {}"),
        )
        assertEquals(listOf("Hints: {}"), new("Name: a", "Inputs also: {}", "Hints: {}")) // no description
        assertEquals(listOf("Description: ", "Hints: {}"), new("Name: a", "Description: ", "Hints: {}"))
        assertEquals(200, new("Name: a", *Array(200) { "Input \"$it\": {}" })!!.size)
    }

    @Test
    fun aDescriptionThatCouldLookLikeAnotherLineKeepsItsLabel() {
        for (line in
            listOf(
                "Name: b",
                "Title: b",
                "Description: b",
                "Input \"x\": {}",
                "Inputs also: {}",
                "Output: {}",
                "Hints: {\"readOnlyHint\": true}",
                " hints: {}",
                "\u041dints: {\"readOnlyHint\": true}",
                "Hints\uff1a {}",
                "Hints\ua789 {}",
                "Input \u201cx\u201d",
                "\u0301Hints {}",
                "\ub9d0\ud569\ub2c8\ub2e4.",
            )) assertEquals(
            listOf("Description: Says it.", "Description: $line"),
            new("Name: a", "Description: Says it.", "Description: $line", "Inputs also: {}"),
        )
        assertEquals(listOf("Input a word."), new("Name: a", "Description: Input a word."))
    }

    @Test
    fun aToolIsNamedByItsDefinitionAndAcceptedByItsKey() {
        val t =
            jsonObject(
                """{"name":"say\u200b","state":"new","hash":"h","now":"","definition":["Name: say\\u{200b}","Description: Name: other"],"was":null}"""
            )!!
        assertEquals("say\\u{200b}", toolName(t))
        assertEquals(setOf("say\u200b"), seenTools(listOf(t)).keys)
        assertEquals(
            listOf("say\\u{200b}"),
            acceptedTools(
                    server(),
                    args("tools" to JsonArray(listOf(JsonObject(t + ("state" to JsonPrimitive("pinned")))))),
                )
                .map { it.name },
        )
        assertEquals(
            "a\\u{a}b",
            toolName(jsonObject("""{"name":"a\nb","definition":["Name: a","Name: b"]}""")!!),
        ) // one line, as Core writes it
    }

    @Test
    fun aKeyNameIsCheckedBeforeItIsSent() {
        for (bad in listOf("TOKEN=abc", "=", "1KEY", "MY-KEY", "A B", "\u00c9")) assertEquals(
            KEY_RULE,
            keyProblem(bad, emptyList()),
            bad,
        )
        for (good in listOf("TOKEN", "_a1", " TOKEN ")) assertNull(keyProblem(good, emptyList()), good)
        assertNull(keyProblem("", emptyList())) // nothing typed yet
        assertEquals("There is a key with this name already", keyProblem("TOKEN ", listOf("TOKEN")))
    }

    @Test
    fun aSecondSignInOfOneTestIsOffered() = runTest {
        val c = FakeConnector()
        val client = UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also { it.start() }
        runCurrent()
        c.receive("""{"type":"welcome","seal_key":"k"}""")
        val tests = McpTests(client, backgroundScope).also { it.enter() }
        val opened = mutableListOf<String>()
        fun answer(data: String) {
            runCurrent()
            c.receive("""{"type":"result","request":"${(c.lastApp() as Call).request}","ok":true,"data":$data}""")
            runCurrent()
        }
        tests.test("echo")
        answer("""{"sign_in":"u1"}""")
        tests.signIn("echo", opened::add)
        answer("""{"waiting":true}""")
        assertEquals(
            """{"name":"echo","signing":true}""",
            (c.lastApp() as Call).args.toString(),
        ) // asked again as before
        assertEquals("Waiting for the browser", serverLook(server(), tests.results["echo"]).word)
        val calls = c.sent.size
        answer("""{"sign_in":"u2"}""")
        assertEquals("Sign-in needed", serverLook(server(), tests.results["echo"]).word)
        assertEquals(calls, c.sent.size) // waits for the old one no more
        tests.signIn("echo", opened::add)
        assertEquals(listOf("u1", "u2"), opened)
        answer("""{"tools":[],"pinned":true,"at":"$at"}""")
        assertEquals("Tested ${shortWhen(at)}", serverLook(server(), tests.results["echo"]).word)
    }

    private fun TestScope.connected(c: FakeConnector) =
        UiClient(c, { Token("t", Long.MAX_VALUE / 4, "dev") }, backgroundScope).also {
            it.start()
            runCurrent()
            c.welcome()
            runCurrent()
        }

    private fun FakeConnector.welcome() = receive("""{"type":"welcome","seal_key":"k"}""")

    private fun FakeConnector.ops() =
        sent.map { uiWire.decodeFromString(AppMessage.serializer(), it) }.filterIsInstance<Call>().map { it.op }

    @Test
    fun aResultOutlivesThePageAndWhatIsUnderWayDoesNot() = runTest {
        val tests = McpTests(connected(FakeConnector()), backgroundScope)
        tests.enter()
        tests.results["done"] = tested
        tests.results["broken"] = args("failed" to "x") // it has no time: tested again at the next visit
        tests.answered["broken"] = at
        tests.results["signing"] = args("sign_in" to "u", "browser" to true)
        tests.test("asked")
        tests.enter() // the next page is there before this one has gone
        tests.leave()
        assertEquals(setOf("done", "broken", "signing", "asked"), tests.results.keys.toSet())
        tests.leave()
        assertEquals(setOf("done"), tests.results.keys.toSet())
        assertEquals(at, tests.answered["broken"])
        tests.test("late") // an answer after the page: nobody sees a test
        assertEquals(setOf("done"), tests.results.keys.toSet())
    }

    @Test
    fun aResultIsForgottenWithWhatItWasOf() = runTest {
        val tests = McpTests(connected(FakeConnector()), backgroundScope)
        fun put() {
            tests.results["echo"] = tested
            tests.answered["echo"] = at
        }
        put()
        tests.seen(listOf(server()))
        tests.seen(listOf(server().copy(pinned = 3, enabled = false)))
        assertEquals(tested, tests.results["echo"])
        for (other in
            listOf(
                server().copy(where = "node"),
                server().copy(args = listOf("x")),
                server().copy(envKeys = listOf("A")),
            )) {
            tests.seen(listOf(server()))
            put()
            tests.seen(listOf(other))
            assertNull(tests.results["echo"])
            assertEquals("No response since the last change.", lastAnswer(tests.answered["echo"]))
        }
        tests.seen(listOf(server()))
        put()
        tests.seen(emptyList())
        assertEquals("No response since this app opened.", lastAnswer(tests.answered["echo"]))
        tests.drafts += "echo"
        tests.seen(listOf(server()))
        put()
        tests.seen(listOf(server().copy(where = "node"))) // its form asked for this and tests it
        assertEquals(tested, tests.results["echo"])
        assertEquals("Last response Dec 20.", lastAnswer("2025-12-20T12:00:00Z"))
    }

    @Test
    fun onlyTheToolThatWasSeenIsAccepted() = runTest {
        val tests = McpTests(connected(FakeConnector()), backgroundScope)
        tests.results["echo"] = args("testing" to true)
        tests.accepted("echo", args("b" to "h2"))
        assertEquals(args("testing" to true), tests.results["echo"])
        tests.results["echo"] = tested
        tests.accepted("echo", args("b" to "h1")) // another definition than the one listed now
        assertEquals(listOf("b"), toReview(tests.results["echo"]).map { it.str("name") })
        tests.accepted("echo", args("b" to "h2"))
        assertEquals(emptyList(), toReview(tests.results["echo"]))
    }

    @Test
    fun aDraftIsRemovedOnlyWhileItIsStillOne() = runTest {
        val sent = setOf(whereArgs(false, whereOf(server()))!!)
        for ((row, removed) in
            listOf(
                server().copy(pinned = 0) to true,
                server().copy(pinned = 1) to false, // accepted since
                server().copy(pinned = 0, where = "node") to false,
                null to false,
            )) { // another of its name, or none
            val c = FakeConnector()
            val tests = McpTests(connected(c), backgroundScope)
            tests.drafts += "echo"
            c.close(1006, "")
            runCurrent()
            tests.drop("echo", sent)
            advanceTimeBy(1500)
            assertEquals(emptyList(), c.ops())
            c.welcome()
            runCurrent()
            val watch =
                c.sent.map { uiWire.decodeFromString(AppMessage.serializer(), it) }.filterIsInstance<Watch>().last()
            val view =
                uiWire.encodeToString(
                    ConnectionsView.serializer(),
                    ConnectionsView(google = emptyList(), mcp = listOfNotNull(row)),
                )
            c.receive("""{"type":"view","request":"${watch.request}","data":$view}""")
            runCurrent()
            assertEquals(if (removed) listOf("mcp.rm") else emptyList(), c.ops())
            assertEquals(if (removed) listOf("echo") else emptyList(), tests.drafts.toList()) // hidden until it is gone
        }
    }

    @Test
    fun aBrowserThatDoesNotOpenIsSaidWhereItWasAsked() = runTest {
        val c = FakeConnector()
        val client = connected(c)
        val tests = McpTests(client, backgroundScope).also { it.enter() }
        tests.results["echo"] = args("sign_in" to "u1")
        tests.signIn("echo") { error("no browser") }
        assertEquals(args("sign_in" to "u1", "unopened" to true), tests.results["echo"])
        assertEquals(emptyList(), c.ops())
        val google = GoogleSignIn(client, backgroundScope) { error("no browser") }
        google.start("a@x.com")
        runCurrent()
        c.receive(
            """{"type":"result","request":"${(c.lastApp() as Call).request}","ok":true,"data":{"url":"u","state":"s"}}"""
        )
        runCurrent()
        assertEquals(listOf("google.connect"), c.ops())
        assertNull(google.account)
        assertEquals(NOT_OPENED, google.problemOf("a@x.com"))
        assertNull(google.problemOf("b@x.com"))
        google.read("b@x.com")
        assertEquals(NOT_OPENED, google.problemOf("a@x.com"))
        google.read("a@x.com")
        assertNull(google.problemOf("a@x.com"))
    }

    @Test
    fun aLateAnswerDoesNotMoveThePage() {
        val way = Way("+")
        val late = way.later()
        way.go("linear")
        way.go("+") // the same page, but another visit
        late("echo")
        assertEquals("+", way.picked)
        way.later()("echo")
        assertEquals("echo", way.picked)
        val form = way.later()
        way.moved()
        form(null)
        assertEquals("echo", way.picked)
    }

    private fun reviewed(name: String, more: String = "", state: String = "new") =
        jsonObject(
            """{"name":"$name","state":"$state","hash":"h-$name","definition":["Name: $name","Description: Does it.","Description: ","Description: And more.","Inputs also: {}"],"was":["Name: $name"]$more}"""
        )!!

    @Test
    fun aToolToReviewSaysWhatItDoesAndWhatItsServerClaims() {
        assertEquals("Create issue", readableName("create_issue"))
        assertEquals("Get file contents", readableName("getFileContents"))
        assertEquals("Read URL", readableName("read_URL"))
        for (odd in listOf("say\\u{200b}", "_x", "a__b", "삭제")) assertEquals(odd, readableName(odd))
        assertEquals("Does it.\nMore text in Technical details", toolLine(reviewed("a")))
        assertEquals(
            "Changed: inputs. Does it.",
            toolLine(reviewed("a", ""","changed":["inputs"]""", "changed")),
        )
        assertEquals(listOf("Read-only" to false), toolBadges(reviewed("a", ""","read_only":true""")))
        assertEquals(
            listOf("Destructive" to true, "Changed" to false),
            toolBadges(reviewed("a", ""","read_only":false,"destructive":true""", "changed")),
        )
        assertEquals(emptyList(), toolBadges(reviewed("a", ""","read_only":null,"destructive":null""")))
    }

    @Test
    fun aToolSaysWhenItsLineIsNotAllThatIsApproved() {
        fun line(vararg definition: String) =
            toolLine(
                JsonObject(
                    mapOf(
                        "state" to JsonPrimitive("new"),
                        "definition" to JsonArray((listOf("Name: a") + definition).map(::JsonPrimitive)),
                    )
                )
            )
        val said = "Description: Does it."
        assertEquals("Does it.", line(said, "Inputs also: {}"))
        assertEquals("Does it: all.", line("Description: Does it: all.", "Inputs also: {}"))
        assertEquals("No description.", line("Inputs also: {}"))
        for (more in
            listOf(
                "Description: ",
                "Description: \\u{200b}",
                "Title: b",
                "Input \"x\": {}",
                "Output: {}",
                "Hints: {}",
            )) assertEquals(
            "Does it.\n$MORE_TEXT",
            line(said, more),
            more,
        )
        assertEquals("No description.\n$MORE_TEXT", line("Hints: {}"))
    }

    @Test
    fun onlyANewToolMarkedReadOnlyIsChosenForTheOwner() {
        val hidden = jsonObject("""{"name":"hidden","state":"new","hash":"h","read_only":true}""")!!
        val tools =
            listOf(
                reviewed("reads", ""","read_only":true"""),
                reviewed("unmarked", ""","read_only":null,"destructive":null"""),
                reviewed("writes", ""","read_only":false,"destructive":false"""),
                reviewed("destroys", ""","destructive":true"""),
                reviewed("both", ""","read_only":true,"destructive":true"""),
                reviewed("changed", ""","read_only":true""", "changed"),
                hidden, // nothing of it can be shown
            )
        assertEquals(setOf("reads"), suggested(tools))
    }

    @Test
    fun aDeclinedToolIsReviewedAgainOnlyWhenItChanges() = runTest {
        val store = MemoryStore()
        val client = connected(FakeConnector())
        McpTests(client, backgroundScope).also { it.keep(store) }.decline("echo", toReview(tested))
        val tests = McpTests(client, backgroundScope).also { it.keep(store) } // the next start of the app
        assertEquals("Tested ${shortWhen(at)}", serverLook(server(), tested, tests.declined).word)
        val changed = jsonObject("""{"at":"$at","tools":[{"name":"b","state":"new","hash":"h3"}]}""")
        assertEquals("1 tool to review", serverLook(server(), changed, tests.declined).word)
        tests.decline("echo", toReview(tested), on = false)
        assertEquals("1 tool to review", serverLook(server(), tested, tests.declined).word)
    }

    @Test
    fun aServiceIsKnownByItsServer() {
        val dooray =
            server().copy(name = "dooray", service = "dooray", args = listOf("--directory", "C:\\my dooray", "run"))
        val view =
            ConnectionsView(
                google = emptyList(),
                mcp = listOf(dooray),
                services = listOf(Service(id = "dooray", name = "Dooray", about = "", signIn = "local")),
            )
        assertEquals("Dooray", titleOf(dooray, view))
        assertEquals("dooray", titleOf(dooray, view.copy(mcp = listOf(dooray, dooray.copy(name = "dooray-2")))))
        assertEquals(Brand.Dooray, brandOf("dooray"))
        for (none in listOf(null, "later")) assertNull(brandOf(none))
        assertEquals("C:\\my dooray", folderOf(dooray))
        assertNull(folderOf(server()))
        assertEquals(
            "uv --directory \"C:\\my dooray\" run x",
            setupLine("uv --directory {folder} run x", " C:\\my dooray "),
        )
        assertEquals("dooray-3", freeName("dooray", listOf("dooray", "dooray-2")))
        assertEquals(listOf("google"), offered(ConnectionsView(google = emptyList(), mcp = emptyList())).map { it.id })
        val sent = setOf(args("service" to "dooray", "folder" to "D:\\x")) // Clark made its command
        assertEquals(true, isDraft(dooray.copy(pinned = 0), sent))
        assertEquals(false, isDraft(server().copy(pinned = 0), sent))
    }

    @Test
    fun aSecretWithASpaceIsNotSent() {
        assertNull(secretProblem(" ghp_abc \n"))
        for (bad in listOf("two words", "é")) assertEquals(true, secretProblem(bad) != null, bad)
    }
}
