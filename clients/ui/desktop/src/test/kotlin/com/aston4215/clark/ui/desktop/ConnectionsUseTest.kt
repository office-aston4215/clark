package com.aston4215.clark.ui.desktop

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.ImageComposeScene
import androidx.compose.ui.Modifier
import androidx.compose.ui.input.key.Key
import androidx.compose.ui.input.key.KeyEvent
import androidx.compose.ui.input.key.KeyEventType
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.platform.UriHandler
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.semantics.SemanticsNode
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.semantics.getOrNull
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.unit.dp
import com.aston4215.clark.ui.C
import com.aston4215.clark.ui.ClarkTheme
import com.aston4215.clark.ui.ConnectionsScreen
import com.aston4215.clark.ui.I
import com.aston4215.clark.ui.IconBtn
import com.aston4215.clark.ui.LocalMenuButton
import com.aston4215.clark.ui.LocalShell
import com.aston4215.clark.ui.Shell
import kotlin.test.Test
import kotlin.test.assertEquals
import kotlin.test.assertTrue
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonNull
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** Connections used: what each act sends to Clark. Its pictures are in `build/shots/use-con-*.png`. */
@OptIn(ExperimentalComposeUiApi::class, androidx.compose.ui.InternalComposeUiApi::class)
class ConnectionsUseTest {
    private val OTHER = "+other"
    private var fixtures = Fixtures(edit = ::stored)
    private val opened = mutableListOf<String>()
    private val shown = mutableStateOf(true)

    private fun sent(op: String): List<String> =
        fixtures.calls.filter { it["op"]?.jsonPrimitive?.content == op }.map { (it["args"] as JsonObject).toString() }

    /** The view with the server the test added, as Clark has it: also when the answer was lost. */
    private fun stored(name: String, text: String): String {
        if (name != "connections") return text
        fun last(vararg ops: String) = fixtures.calls.indexOfLast { it["op"]?.jsonPrimitive?.content in ops }
        val row = fixtures.calls.getOrNull(last("mcp.add", "mcp.edit"))?.get("args") as? JsonObject ?: return text
        if (last("mcp.rm") > last("mcp.add") || row["http"] == null) return text
        return text.replace(
            "\"mcp\": [",
            """"mcp": [{"name": ${row["name"]}, "transport": "http", "where": ${row["http"]}, "args": [], "enabled": true, "env_keys": [],
            "pinned": ${if (last("mcp.pin") > 0) 5 else 0}, "testing": false, "used_by": [], "tools": []},""",
        )
    }

    private fun use(
        open: String,
        wide: Boolean = true,
        height: Int = if (wide) 852 else 1200,
        act: suspend (ImageComposeScene, suspend (String?) -> Unit) -> Unit,
    ) =
        shot(
            "use-con-${open.replace("+", "add")}${if (wide) "" else "-phone"}",
            if (wide) 948 else 384,
            height,
            1500,
            fixtures,
            act,
        ) { client ->
            ClarkTheme {
                CompositionLocalProvider(
                    LocalUriHandler provides
                        object : UriHandler {
                            override fun openUri(uri: String) {
                                opened += uri
                            }
                        },
                    LocalShell provides Shell(client, client.watch("status"), wide, {}, emptyList(), { true }),
                    LocalMenuButton provides
                        if (wide) null else ({ IconBtn(I.menu, "Open menu", {}, size = 44.dp, iconSize = 20.dp) }),
                ) {
                    Box(Modifier.fillMaxSize().background(C.bg)) { if (shown.value) ConnectionsScreen(client, open) }
                }
            }
        }

    private fun ImageComposeScene.nodes(): List<SemanticsNode> {
        fun all(n: SemanticsNode): List<SemanticsNode> = listOf(n) + n.children.flatMap(::all)
        return semanticsOwners.flatMap { all(it.unmergedRootSemanticsNode) }
    }

    /** What shows a text, or is called it; the last: a dialog stands over its page. */
    private fun ImageComposeScene.find(text: String, first: Boolean = false): SemanticsNode? =
        nodes()
            .let { if (first) it else it.asReversed() }
            .firstOrNull { n ->
                n.config.getOrNull(SemanticsProperties.Text)?.any { it.text == text } == true ||
                    n.config.getOrNull(SemanticsProperties.ContentDescription)?.contains(text) == true
            }

    private fun ImageComposeScene.shows(text: String) = find(text) != null

    /** Presses the button that is or holds [text], unless it is off. */
    private fun ImageComposeScene.press(text: String, first: Boolean = false) {
        val button =
            generateSequence(find(text, first) ?: error("nothing shows \"$text\"")) { it.parent }
                .first { it.config.getOrNull(SemanticsActions.OnClick) != null }
        if (button.config.getOrNull(SemanticsProperties.Disabled) == null)
            button.config[SemanticsActions.OnClick].action!!.invoke()
    }

    private fun ImageComposeScene.put(field: String, text: String) {
        nodes()
            .last {
                it.config.getOrNull(SemanticsActions.SetText) != null &&
                    generateSequence(it) { n -> n.parent }
                        .take(2)
                        .any { n ->
                            n.config.getOrNull(SemanticsProperties.ContentDescription)?.contains(field) == true
                        }
            }
            .config[SemanticsActions.SetText]
            .action!!
            .invoke(AnnotatedString(text))
    }

    private fun ImageComposeScene.type(text: String) {
        for (c in text) sendKeyEvent(
            KeyEvent(
                Key.Unknown,
                KeyEventType.Unknown,
                codePoint = c.code,
                nativeEvent =
                    java.awt.event.KeyEvent(
                        object : java.awt.Component() {},
                        java.awt.event.KeyEvent.KEY_TYPED,
                        0,
                        0,
                        java.awt.event.KeyEvent.VK_UNDEFINED,
                        c,
                    ),
            )
        )
    }

    @Test
    fun theChosenToolsAreApprovedAsTheyWereShown() {
        use("tracker") { scene, settle ->
            assertTrue(scene.shows("Approve 1")) // the new one that its server marks as read-only
            assertTrue(scene.shows("Input \"team_id\", required: {\"type\": \"string\"}")) // a change stands open
            scene.press("Approve create_issue")
            settle(null)
            scene.press("Technical details", first = true) // the approved tools have one too
            settle("use-con-details")
            assertTrue(scene.shows("Hints: {\"destructiveHint\": true, \"readOnlyHint\": false}"))
            scene.press("Approve 2")
            settle("use-con-accepted")
        }
        assertEquals(
            listOf("""{"name":"tracker","tools":{"create_issue":"h1","list_teams":"h5"}}"""),
            sent("mcp.pin"),
        )
        assertEquals(1, sent("mcp.test").size) // accepting reads nothing again
    }

    @Test
    fun declinedToolsStayWithheldAndCanBeReviewedAgain() {
        use("tracker") { scene, settle ->
            scene.press("Decline")
            settle("use-con-declined")
            assertTrue(!scene.shows("Decline"))
            scene.press("Review")
            settle(null)
            assertTrue(scene.shows("Decline"))
        }
        assertEquals(emptyList(), sent("mcp.pin"))
        assertEquals(emptyList(), sent("mcp.edit"))
    }

    private suspend fun ImageComposeScene.fill(
        settle: suspend (String?) -> Unit,
        name: String = "echo",
        address: String = "https://a.example",
    ) {
        put("Name", name)
        put("Address", address)
        settle(null)
    }

    @Test
    fun aServerLeftBeforeItIsAcceptedIsRemoved() {
        use(OTHER) { scene, settle ->
            scene.fill(settle, address = "https://x.example/mcp")
            scene.press("Test")
            settle("use-con-add-found")
            assertEquals(emptyList(), sent("mcp.rm"))
            shown.value = false
            settle(null)
            assertEquals(listOf("""{"name":"echo"}"""), sent("mcp.rm"))
        }
        assertEquals(listOf("""{"http":"https://x.example/mcp","env":{},"name":"echo"}"""), sent("mcp.add"))
        assertEquals(emptyList(), sent("mcp.pin"))
    }

    @Test
    fun aDraftLeftBeforeItsAddIsAnsweredIsRemovedAfterIt() =
        use(OTHER) { scene, settle ->
            fixtures.holds += "mcp.add"
            scene.fill(settle)
            scene.press("Test")
            settle(null)
            scene.press("tracker")
            settle(null)
            assertEquals(emptyList(), sent("mcp.rm"))
            fixtures.release("mcp.add")
            settle(null)
            assertEquals(listOf("""{"name":"echo"}"""), sent("mcp.rm"))
        }

    @Test
    fun aServerAcceptedAndLeftAtOnceStays() {
        for (whole in listOf(true, false)) {
            fixtures = Fixtures(edit = ::stored)
            shown.value = true
            use(OTHER) { scene, settle ->
                scene.fill(settle)
                scene.press("Test")
                settle(null)
                fixtures.holds += "mcp.pin"
                scene.press("Approve 1: echo")
                settle(null)
                if (whole) shown.value = false else scene.press("tracker")
                settle(null)
                fixtures.release("mcp.pin")
                settle(null)
                assertEquals(1, sent("mcp.pin").size)
                assertEquals(emptyList(), sent("mcp.rm"))
            }
        }
    }

    @Test
    fun aRefusedServerIsNotRemoved() {
        fixtures = Fixtures(edit = ::stored, refuses = "mcp.add") // the row is there, another device's
        use(OTHER) { scene, settle ->
            scene.fill(settle)
            scene.press("Test")
            settle("use-con-add-refused")
            scene.press("tracker")
            settle(null)
            assertEquals(1, sent("mcp.add").size)
            assertEquals(emptyList(), sent("mcp.rm"))
        }
    }

    @Test
    fun aRefusedSwitchGoesBack() {
        fixtures = Fixtures(edit = ::stored, refuses = "mcp.edit")
        use("tracker") { scene, settle ->
            repeat(2) {
                scene.press("Server on")
                settle("use-con-switch-refused")
            }
            assertEquals(List(2) { """{"name":"tracker","enabled":false}""" }, sent("mcp.edit"))
        }
    }

    @Test
    fun aTestOfAnAddressThatIsNotShownAnyMoreOffersNothing() =
        use(OTHER) { scene, settle ->
            fixtures.holds += "mcp.add"
            scene.fill(settle)
            scene.press("Test")
            settle(null)
            scene.put("Address", "https://a.example/b")
            settle(null)
            fixtures.release("mcp.add")
            settle("use-con-add-other")
            scene.press("Test") // not Approve
            settle(null)
            assertEquals(emptyList(), sent("mcp.pin"))
            // null takes back what an earlier test may have given
            assertEquals(
                listOf("""{"http":"https://a.example/b","env":{},"sign_in":null,"name":"echo"}"""),
                sent("mcp.edit"),
            )
            scene.press("Approve 1: echo")
            settle(null)
            assertEquals(1, sent("mcp.pin").size)
        }

    @Test
    fun aLateAcceptDoesNotLeaveTheNextForm() =
        use(OTHER) { scene, settle ->
            scene.fill(settle)
            scene.press("Test")
            settle(null)
            fixtures.holds += "mcp.pin"
            scene.press("Approve 1: echo")
            settle(null)
            scene.press("tracker")
            settle(null)
            scene.press("Add a connection")
            settle(null)
            scene.press("Add: Other MCP server")
            settle(null)
            settle(null)
            scene.fill(settle, "second")
            fixtures.release("mcp.pin")
            settle("use-con-add-second")
            scene.press("Test")
            settle(null)
            assertEquals(
                listOf("echo", "second"),
                sent("mcp.add").map { Json.parseToJsonElement(it).jsonObject.getValue("name").jsonPrimitive.content },
            )
            assertEquals(emptyList(), sent("mcp.rm"))
        }

    @Test
    fun aLateGoogleSignInDoesNotLeaveTheNextForm() =
        use("+") { scene, settle ->
            fixtures.holds += "google.wait"
            scene.press("Add: Google")
            settle("use-con-add-google")
            scene.press("Sign in with Google")
            settle("use-con-google-wait")
            assertEquals(1, sent("google.wait").size)
            scene.press("Cancel")
            settle(null)
            scene.press("Add: Other MCP server")
            settle(null)
            settle(null)
            scene.fill(settle)
            fixtures.release("google.wait")
            settle(null)
            scene.press("Test")
            settle(null)
            assertEquals(1, sent("mcp.add").size)
        }

    @Test
    fun aDraftIsRemovedWhenTheConnectionIsBack() =
        use(OTHER) { scene, settle ->
            fixtures.holds += "mcp.add"
            scene.fill(settle)
            scene.press("Test")
            settle(null)
            fixtures.reachable = false
            fixtures.drop()
            settle("use-con-add-lost") // stored, and its answer lost
            shown.value = false
            settle(null)
            assertEquals(emptyList(), sent("mcp.rm"))
            fixtures.reachable = true
            repeat(25) { if (sent("mcp.rm").isEmpty()) settle(null) } // the app waits longer after each try
            assertEquals(listOf("""{"name":"echo"}"""), sent("mcp.rm"))
        }

    @Test
    fun aDraftWhoseAnswerWasLostIsStillTheFormsOwn() =
        use(OTHER) { scene, settle ->
            fixtures.holds += "mcp.add"
            scene.fill(settle)
            scene.press("Test")
            settle(null)
            fixtures.drop()
            fixtures.holds.clear()
            repeat(5) { settle(null) }
            scene.press("Test")
            settle("use-con-add-back")
            assertEquals(1, sent("mcp.edit").size)
            assertEquals(1, sent("mcp.add").size)
        }

    @Test
    fun aServerOfAnotherDeviceIsNotEditedAfterALostAdd() {
        fixtures =
            Fixtures(
                edit = { name, text ->
                    stored(name, text).replace("\"https://a.example\"", "\"https://other.example\"")
                }
            )
        use(OTHER) { scene, settle ->
            fixtures.holds += "mcp.add"
            scene.fill(settle)
            scene.press("Test")
            settle(null)
            fixtures.drop()
            fixtures.holds.clear()
            repeat(5) { settle(null) }
            scene.press("Test")
            settle("use-con-add-taken") // says that the name is taken, and the name can be changed
            assertTrue(scene.shows("A server with this name exists already"))
            assertEquals(emptyList(), sent("mcp.edit"))
            assertEquals(1, sent("mcp.add").size)
            scene.put("Name", "echo2")
            settle(null)
            scene.press("Test")
            settle(null)
            assertEquals(2, sent("mcp.add").size)
            assertEquals(emptyList(), sent("mcp.rm"))
        }
    }

    @Test
    fun theFieldThatEditOpensHasTheCursor() =
        use("filesystem", height = 1300) { scene, settle ->
            scene.press("Add key")
            settle(null)
            scene.type("NEW")
            settle("use-con-key-focus")
            scene.put("Value", "v")
            settle(null)
            scene.press("Save")
            settle(null)
            assertEquals(
                setOf("FS_TOKEN", "NEW"),
                Json.parseToJsonElement(sent("mcp.edit").single()).jsonObject.getValue("env").jsonObject.keys,
            )
        }

    @Test
    fun aSignInWaitsForTheBrowser() {
        for (wide in listOf(true, false)) {
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        if (name == "calls/mcp.test") """{"sign_in": "https://x.example"}""" else text
                    }
                )
            use("tracker", wide) { scene, settle ->
                fixtures.holds += "mcp.test"
                scene.press("Sign in")
                settle("use-con-browser-${if (wide) "win" else "phone"}")
            }
            assertEquals("""{"name":"tracker","signing":true}""", sent("mcp.test").last())
        }
        assertEquals(List(2) { "https://x.example" }, opened)
    }

    @Test
    fun aBadKeyNameIsNotSentAndLeavesTheStoredKeyAlone() {
        use("filesystem", height = 1300) { scene, settle ->
            scene.press("Add key")
            settle(null)
            scene.put("Key name", "A=")
            scene.put("Value", "v")
            settle("use-con-key-bad")
            scene.press("Save")
            settle(null)
            assertEquals(emptyList(), sent("mcp.edit"))
            scene.put("Key name", "A")
            settle(null)
            scene.press("Save")
            settle(null)
        }
        val env = Json.parseToJsonElement(sent("mcp.edit").single()).jsonObject.getValue("env").jsonObject
        assertEquals(setOf("FS_TOKEN", "A"), env.keys)
        assertEquals(JsonNull, env["FS_TOKEN"]) // kept as it is stored
    }

    @Test
    fun aCommandIsAddedWithItsKeyOnThePhone() {
        use(OTHER, wide = false) { scene, settle ->
            scene.press("Local")
            settle(null)
            scene.put("Name", "echo")
            scene.put("Command on the Main PC", "npx -y \"C:\\My Docs\"")
            scene.press("Add key")
            settle(null)
            scene.put("Key name", "A=")
            scene.put("Value", "v")
            settle("use-con-add-phone-bad")
            scene.press("Test")
            settle(null)
            assertEquals(emptyList(), sent("mcp.add"))
            scene.put("Key name", "A")
            settle(null)
            scene.press("Test")
            settle("use-con-add-phone-found")
        }
        val add = Json.parseToJsonElement(sent("mcp.add").single()).jsonObject
        assertEquals("""["-y","C:\\My Docs"]""", add["args"].toString())
        assertEquals(setOf("A"), add.getValue("env").jsonObject.keys)
    }

    @Test
    fun removingAsksOnceAndNotWhileATriggerNeedsTheAccount() {
        use("me@gmail.com") { scene, settle ->
            scene.press("Remove")
            settle("use-con-held")
        }
        assertEquals(emptyList(), sent("google.rm"))
        use("filesystem") { scene, settle ->
            scene.press("Remove")
            settle("use-con-remove")
            assertEquals(emptyList(), sent("mcp.rm"))
        }
    }

    @Test
    fun anInvitedPersonGivesTheirProjectBeforeNewMail() {
        for (wide in listOf(true, false)) {
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        if (name != "connections") text
                        else
                            text
                                .replaceFirst("{", """{"push_ready": true, "pubsub_project": "", """)
                                .replace("\"pubsub\": true, \"fcm\": true", "\"pubsub\": false, \"fcm\": false")
                    }
                )
            use("me@gmail.com", wide) { scene, settle ->
                assertTrue(!scene.shows("Phone push notifications (Firebase)") && !scene.shows("Use this account"))
                scene.put("Google Cloud project ID", " my-project-1 ")
                settle("use-con-project${if (wide) "" else "-phone"}")
                scene.press("Save")
                settle(null)
            }
            assertEquals(listOf("""{"project":"my-project-1"}"""), sent("google.pubsub_project"))
        }
    }

    @Test
    fun aServiceIsConnectedWithWhatItNeeds() {
        // the four that are added in the fixture are offered again here
        fixtures =
            Fixtures(
                edit = { name, text ->
                    if (name == "connections")
                        text.replace(
                            Regex("\"mcp\": \\[.*?\\],\\s*\"redirect\"", RegexOption.DOT_MATCHES_ALL),
                            "\"mcp\": [], \"redirect\"",
                        )
                    else text
                }
            )
        for (wide in listOf(true, false)) use("+", wide) { scene, settle ->
            val where = if (wide) "win" else "phone"
            for (service in listOf("Notion", "GitHub", "Slack", "Dooray", "KakaoTalk")) {
                scene.press("Connect: $service")
                settle("use-con-connect-${service.lowercase()}-$where")
                if (service == "GitHub") scene.put("Personal access token", "ghp_x")
                if (service == "Slack") {
                    scene.put("Client ID", "1.2")
                    settle(null)
                    scene.press("Connect") // half of what it needs: nothing is sent
                    scene.put("Client secret", "s3cret")
                }
                settle(null)
                scene.press("Connect")
                settle("use-con-connected-${service.lowercase()}-$where")
                scene.press("Cancel")
                settle(null)
            }
        }
        val added = sent("mcp.add").take(5).map { Json.parseToJsonElement(it).jsonObject }
        assertEquals(10, sent("mcp.add").size)
        assertEquals(
            listOf("notion", "github", "slack", "dooray", "kakaotalk"),
            added.map { it.getValue("name").jsonPrimitive.content },
        )
        assertEquals("""{"http":"https://mcp.notion.com/mcp","name":"notion"}""", added[0].toString())
        assertEquals(setOf("token"), added[1].getValue("sign_in").jsonObject.keys)
        assertEquals(setOf("client_id", "client_secret"), added[2].getValue("sign_in").jsonObject.keys)
        assertEquals(
            """{"service":"dooray","folder":"D:\\projects\\dooray-mcp","name":"dooray"}""",
            added[3].toString(),
        )
        assertTrue("ghp_x" !in fixtures.calls.toString() && "s3cret" !in fixtures.calls.toString()) // sealed
        assertEquals(emptyList(), sent("mcp.pin"))
    }

    @Test
    fun theDooraySignInIsStartedOnce() {
        for (wide in listOf(true, false)) {
            fixtures = Fixtures()
            use("dooray", wide) { scene, settle ->
                fixtures.holds += "mcp.login"
                scene.press("Sign in")
                settle("use-con-login-${if (wide) "win" else "phone"}")
                scene.press("Waiting…")
                settle(null)
            }
            assertEquals(listOf("""{"name":"dooray"}"""), sent("mcp.login"))
        }
    }

    @Test
    fun aTokenIsReplacedWhereTheServerFailed() {
        for (wide in listOf(true, false)) {
            fixtures = Fixtures(refuses = "mcp.test")
            use("github", wide, 1400) { scene, settle ->
                scene.press("Replace: access token")
                settle("use-con-replace-${if (wide) "win" else "phone"}")
                scene.put("Access token", "ghp_new")
                settle(null)
                scene.press("Save")
                settle(null)
            }
            val edit = Json.parseToJsonElement(sent("mcp.edit").single()).jsonObject
            assertEquals(setOf("sign_in", "name"), edit.keys)
            assertEquals(setOf("token"), edit.getValue("sign_in").jsonObject.keys)
        }
    }

    @Test
    fun whatANewServerSaysIsShownLineByLine() {
        val line =
            "A line that is long enough to wrap beside the name on both of the screens, so that its end Accepted by Clark"
        for (wide in listOf(true, false)) {
            fixtures =
                Fixtures(
                    edit = { name, text ->
                        if (name != "calls/mcp.test") stored(name, text)
                        else
                            """{"at": "2026-12-20T05:02:00Z", "tools": [
                {"name": "a", "state": "new", "hash": "h1", "changed": [], "now": "$line\n$line", "was": null, "definition": ["Name: a", "Description: $line", "Description: $line",
                    "Input \"path\", required: {\"description\": \"$line\", \"type\": \"string\"}", "Inputs also: {\"required\": [\"path\"], \"type\": \"object\"}", "Hints: {\"readOnlyHint\": true}"]},
                {"name": "c", "state": "new", "hash": "h3", "changed": [], "now": "", "was": null, "definition": ["Name: c", "Inputs also: {}"]},
                {"name": "d", "state": "new", "hash": "h4", "changed": [], "now": "Not shown.", "was": null}]}"""
                    }
                )
            use(OTHER, wide, if (wide) 1400 else 2000) { scene, settle ->
                scene.fill(settle)
                scene.press("Test")
                settle(null)
                scene.press("Technical details")
                settle("use-con-add-lines-${if (wide) "win" else "phone"}")
                assertTrue(scene.shows("Hints: {\"readOnlyHint\": true}"))
                assertTrue(!scene.shows("Approve d")) // no definition, no switch
                assertTrue(!scene.shows("Approve 2: echo")) // nothing is chosen for the owner: no mark
                scene.press("Select all")
                settle(null)
                scene.press("Approve 2: echo")
                settle(null)
            }
            assertEquals(listOf("""{"name":"echo","tools":{"a":"h1","c":"h3"}}"""), sent("mcp.pin"))
        }
    }
}
