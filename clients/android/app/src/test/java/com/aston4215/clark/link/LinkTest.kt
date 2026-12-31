package com.aston4215.clark.link

import com.aston4215.clark.Auth
import com.aston4215.clark.BinaryFrame
import com.aston4215.clark.CutIn
import com.aston4215.clark.DeviceMessage
import com.aston4215.clark.EXPIRED
import com.aston4215.clark.EmergencyStop
import com.aston4215.clark.Fcm
import com.aston4215.clark.FileResult
import com.aston4215.clark.Form
import com.aston4215.clark.Hello
import com.aston4215.clark.LinkMessage
import com.aston4215.clark.NotifyState
import com.aston4215.clark.OUTDATED
import com.aston4215.clark.R
import com.aston4215.clark.RECONNECT_FIRST_SECONDS
import com.aston4215.clark.RECONNECT_MAX_SECONDS
import com.aston4215.clark.REFRESH_MARGIN_SECONDS
import com.aston4215.clark.REFUSED
import com.aston4215.clark.ReadCritical
import com.aston4215.clark.State
import com.aston4215.clark.TalkEnd
import com.aston4215.clark.wire
import java.io.IOException
import java.util.concurrent.CountDownLatch
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

private const val NOW = 1_000_000L
private const val WELCOME = """{"type":"welcome","device_id":"device-1"}"""

private class FakeSessions(var stored: Session?) : Sessions {
    override fun load() = stored

    override fun saveIf(expected: String, session: Session) =
        (stored?.refreshToken == expected).also { if (it) stored = session }

    override fun clearIf(refreshToken: String) {
        if (stored?.refreshToken == refreshToken) stored = null
    }
}

private class FakeSocket(val onSend: (String, (Event) -> Unit) -> Unit, val emit: (Event) -> Unit) : Socket {
    val sent = mutableListOf<String>()
    val frames = mutableListOf<ByteArray>()

    override fun send(text: String) {
        sent += text
        onSend(text, emit)
    }

    override fun send(bytes: ByteArray) {
        frames += bytes
    }

    override fun close() {}
}

/** Each attempt runs `attempt(n, emit)`, which may emit events or throw; `onSend` sees every message sent. */
private class FakeConnector(
    val onSend: (String, (Event) -> Unit) -> Unit = { _, _ -> },
    val attempt: (Int, (Event) -> Unit) -> Unit,
) : Connector {
    val sockets = mutableListOf<FakeSocket>()
    @Volatile var main = ""

    override fun target() = main

    private var attempts = 0

    override fun open(onEvent: (Event) -> Unit): Socket {
        attempt(++attempts, onEvent)
        return FakeSocket(onSend, onEvent).also { sockets += it }
    }
}

/** Sleeps are recorded; the run ends (as when the service stops) after `limit` of them. */
private class Sleeps(val limit: Int) {
    val made = mutableListOf<Long>()

    fun sleep(ms: Long) {
        made += ms
        if (made.size >= limit) throw InterruptedException("test over")
    }
}

private fun session(token: String = "access-1", refresh: String = "refresh-1", expiresAt: Long = NOW + 3600) =
    Session(token, refresh, expiresAt, "user")

private fun link(
    sessions: Sessions,
    connector: Connector,
    sleeps: Sleeps,
    refresh: (String) -> Session = { error("no refresh expected") },
    outbox: Outbox = Outbox(),
    onNotify: (NotifyState, Boolean) -> Unit = { _, _ -> },
    log: (String) -> Unit = {},
    onStatus: (LinkStatus) -> Unit = {},
    onSignedOut: () -> Unit = {},
    awaitNetwork: () -> Unit = {},
    onVoice: (LinkMessage) -> Unit = {},
    onFrame: (ByteArray) -> Unit = {},
    onDropped: () -> Unit = {},
    hardwareId: String? = null,
    onAdopted: (String) -> Unit = {},
    capabilities: () -> List<String> = { listOf("voice", "control") },
    onAttempt: (Boolean) -> Unit = {},
) =
    Link(
        "device-1",
        "Pixel",
        sessions,
        refresh,
        connector,
        outbox,
        onNotify,
        log,
        onStatus,
        onSignedOut,
        now = { NOW },
        sleep = sleeps::sleep,
        awaitNetwork = awaitNetwork,
        onVoice = onVoice,
        onFrame = onFrame,
        onDropped = onDropped,
        hardwareId = hardwareId,
        onAdopted = onAdopted,
        capabilities = capabilities,
        onAttempt = onAttempt,
    )

private fun sentTypes(socket: FakeSocket) =
    socket.sent.map { wire.decodeFromString(DeviceMessage.serializer(), it)::class.simpleName }

class LinkTest {
    @Test
    fun waitsForNetworkBeforeConnecting() {
        val network = CountDownLatch(1)
        val connector = FakeConnector { _, emit -> emit(Event.Closed(1006, "gone")) }
        val thread = Thread {
            runCatching {
                link(FakeSessions(session()), connector, Sleeps(limit = 1), awaitNetwork = network::await).run()
            }
        }
        thread.start()
        Thread.sleep(200)
        assertEquals(0, connector.sockets.size) // no open while there is no network
        network.countDown()
        thread.join(5_000)
        assertEquals(1, connector.sockets.size)
    }

    @Test
    fun everyKindOfDropReconnectsWithoutACountLimit() {
        val sleeps = Sleeps(limit = 100)
        val connector = FakeConnector { n, emit ->
            when (n % 5) {
                0 -> throw IOException("unreachable")
                1 -> throw IllegalStateException("anything else")
                2 -> emit(Event.Closed(4003, "refused"))
                3 -> emit(Event.Failed(IOException("reset")))
                else -> {
                    emit(Event.Text(WELCOME))
                    emit(Event.Text("""{"type":"bye","reason":"x"}"""))
                    emit(Event.Closed(1001, "going away"))
                }
            }
        }
        assertThrows(InterruptedException::class.java) { link(FakeSessions(session()), connector, sleeps).run() }
        assertEquals(100, sleeps.made.size)
        assertEquals(60, connector.sockets.size) // every attempt but the 40 whose open threw
    }

    @Test
    fun anAttemptSaysWhetherTheComputerAnswered() {
        val answers = mutableListOf<Boolean>()
        val connector = FakeConnector { n, emit ->
            when (n) {
                1 -> throw IOException("unreachable")
                2 -> emit(Event.Failed(IOException("502")))
                3 -> emit(Event.Closed(OUTDATED, "protocol 1")) // it refuses this app, so it is there
                else -> {
                    emit(Event.Text(WELCOME))
                    emit(Event.Failed(IOException("reset")))
                }
            }
        }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 4), onAttempt = { answers += it }).run()
        }
        assertEquals(listOf(false, false, true, true, false), answers)
    }

    @Test
    fun failedAttemptsBackOffToThirtySecondsAndAWelcomeResets() {
        val sleeps = Sleeps(limit = 9)
        val connector = FakeConnector { n, emit ->
            if (n == 8) {
                emit(Event.Text(WELCOME))
                emit(Event.Closed(1001, "going away"))
            } else throw IOException("unreachable")
        }
        assertThrows(InterruptedException::class.java) { link(FakeSessions(session()), connector, sleeps).run() }
        assertEquals(listOf(1L, 2, 4, 8, 16, 30, 30, 1, 2).map { it * 1000 }, sleeps.made)
        assertEquals(RECONNECT_FIRST_SECONDS * 1000L, sleeps.made.first())
        assertEquals(RECONNECT_MAX_SECONDS * 1000L, sleeps.made.max())
    }

    @Test
    fun theHelloAdvertisesWhatThePhoneOffersAtThatConnect() {
        assertEquals(listOf("voice", "control"), capabilities(notifications = false, location = false))
        assertEquals(
            listOf("voice", "control", "notifications", "location"),
            capabilities(notifications = true, location = true),
        )
        assertEquals(
            listOf("voice", "control", "files"),
            capabilities(notifications = false, location = false, files = true),
        )
        assertEquals(
            listOf("voice", "control", "health"),
            capabilities(notifications = false, location = false, health = true),
        )
        var granted = false // a grant between two connects shows in the second hello
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session()),
                    connector,
                    Sleeps(limit = 2),
                    capabilities = { capabilities(granted, granted).also { granted = true } },
                )
                .run()
        }
        val sent =
            connector.sockets.map {
                (wire.decodeFromString(DeviceMessage.serializer(), it.sent[0]) as Hello).capabilities
            }
        assertEquals(listOf(listOf("voice", "control"), listOf("voice", "control", "notifications", "location")), sent)
    }

    @Test
    fun aChangeOfCapabilitiesReconnectsOnlyWhenAHelloWentOut() {
        val base = capabilities(false, false)
        val granted = capabilities(true, true)
        assertEquals(false, capabilitiesChanged(null, granted)) // no hello yet: the next one carries them
        assertEquals(false, capabilitiesChanged(base, base))
        assertEquals(true, capabilitiesChanged(base, granted)) // granted after the hello
        assertEquals(true, capabilitiesChanged(granted, base)) // revoked
    }

    @Test
    fun theFullStateFollowsEveryWelcomeAndNotifyReachesTheApp() {
        val notified = mutableListOf<Long>()
        val notify = java.io.File(System.getProperty("clark.samples")!!, "notify.json").readText()
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Text(notify))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session()),
                    connector,
                    Sleeps(limit = 2),
                    outbox = Outbox().apply { update(State(screenOn = true)) },
                    onNotify = { state, _ -> notified += state.version },
                )
                .run()
        }
        for (socket in connector.sockets) {
            assertEquals(listOf("Hello", "State"), sentTypes(socket))
            val hello = wire.decodeFromString(DeviceMessage.serializer(), socket.sent[0]) as Hello
            assertEquals(
                listOf("access-1", "device-1", Form.PLATFORM),
                listOf(hello.token, hello.deviceId, hello.platform),
            )
            assertEquals(true, (wire.decodeFromString(DeviceMessage.serializer(), socket.sent[1]) as State).screenOn)
        }
        assertEquals(listOf(7L, 7L), notified)
    }

    @Test
    fun voiceMessagesAndFramesBothWays() {
        val outbox = Outbox()
        val frame = BinaryFrame.pack(BinaryFrame.TTS, 4, byteArrayOf(1, 0))
        val voice = mutableListOf<String?>()
        val frames = mutableListOf<ByteArray>()
        var dropped = 0
        val logged = mutableListOf<String>()
        val connector =
            FakeConnector(
                onSend = { text, emit -> if (text.contains("\"cut_in\"")) emit(Event.Closed(1000, "done")) },
                attempt = { _, emit ->
                    emit(Event.Text(WELCOME))
                    emit(Event.Binary(frame))
                    emit(Event.Text("""{"type":"talk_end","conversation_id":"c"}"""))
                    emit(Event.Text("""{"type":"stop"}"""))
                },
            )
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session()),
                    connector,
                    Sleeps(limit = 1),
                    outbox = outbox,
                    log = { logged += it },
                    onVoice = { message ->
                        voice += message::class.simpleName
                        if (message is TalkEnd) error("a voice failure") // must not drop the link
                        outbox.sendVoice(BinaryFrame.pack(BinaryFrame.MIC, 0, byteArrayOf(2, 0)))
                        outbox.sendVoice(CutIn("c"))
                    },
                    onFrame = {
                        frames += it
                        error("a frame failure")
                    },
                    onDropped = { dropped++ },
                )
                .run()
        }
        assertEquals(listOf("TalkEnd", "Stop"), voice)
        assertEquals(listOf(frame.toList()), frames.map { it.toList() })
        val socket = connector.sockets[0]
        assertEquals(listOf("Hello", "State", "CutIn"), sentTypes(socket))
        assertEquals(listOf(listOf<Byte>(1, 0, 0, 0, 0, 2, 0)), socket.frames.map { it.toList() })
        assertEquals(1, dropped)
        assertTrue(logged.any { it.startsWith("voice message TalkEnd failed") })
        assertFalse(outbox.sendVoice(CutIn("c"))) // disconnected: dropped (the caller knows), never sent later
        assertEquals(null, outbox.takeVoice())
    }

    @Test
    fun anExpiredCloseRefreshesBeforeTheNextHelloAndStoresTheRotatedToken() {
        val sessions = FakeSessions(session())
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(EXPIRED, "expired"))
        }
        assertThrows(InterruptedException::class.java) {
            link(
                    sessions,
                    connector,
                    Sleeps(limit = 2),
                    refresh = { old ->
                        assertEquals("refresh-1", old)
                        session("access-2", "refresh-2")
                    },
                )
                .run()
        }
        val second = wire.decodeFromString(DeviceMessage.serializer(), connector.sockets[1].sent[0]) as Hello
        assertEquals("access-2", second.token)
        assertEquals("refresh-2", sessions.stored!!.refreshToken)
    }

    @Test
    fun theTokenIsRefreshedWhileConnectedAndSentAsAuth() {
        val connector =
            FakeConnector(
                onSend = { text, emit -> if (text.contains("\"auth\"")) emit(Event.Closed(1000, "done")) },
                attempt = { _, emit -> emit(Event.Text(WELCOME)) },
            )
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session(expiresAt = NOW + REFRESH_MARGIN_SECONDS + 1)),
                    connector,
                    Sleeps(limit = 1),
                    refresh = { session("access-2", "refresh-2") },
                )
                .run()
        }
        // The first session was fresh enough for the hello; its refresh came during the connection.
        assertEquals(listOf("Hello", "State", "Auth"), sentTypes(connector.sockets[0]))
        assertEquals(
            "access-2",
            (wire.decodeFromString(DeviceMessage.serializer(), connector.sockets[0].sent[2]) as Auth).token,
        )
    }

    @Test
    fun aRemovedDeviceOrAnotherUsersSessionEndsTheSessionAndShowsSignedOut() {
        val removed = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Text("""{"type":"bye","reason":"removed"}"""))
            emit(Event.Closed(REFUSED, "removed"))
        }
        val notOwner = FakeConnector { _, emit -> // refused at the hello: the bye comes instead of the welcome
            emit(Event.Text("""{"type":"bye","reason":"not the owner"}"""))
            emit(Event.Closed(REFUSED, "not the owner"))
        }
        for (connector in listOf(removed, notOwner)) {
            val sessions = FakeSessions(session())
            link(sessions, connector, Sleeps(limit = 1)).run() // returns at once: no reconnect, no sleep
            assertNull(sessions.stored)
            assertEquals(1, connector.sockets.size)
        }
    }

    @Test
    fun statusFollowsTheLink() {
        val statuses = mutableListOf<LinkStatus>()
        val connector = FakeConnector { n, emit ->
            emit(Event.Text(WELCOME))
            if (n == 1) emit(Event.Closed(1001, "going away"))
            else {
                emit(Event.Text("""{"type":"bye","reason":"removed"}"""))
                emit(Event.Closed(REFUSED, "removed"))
            }
        }
        link(FakeSessions(session()), connector, Sleeps(limit = 5), onStatus = { statuses += it }).run()
        assertEquals(
            listOf(LinkStatus.CONNECTED, LinkStatus.CONNECTING, LinkStatus.CONNECTED),
            statuses,
        ) // signed out ends the run: the service posts it
    }

    @Test
    fun anOutdatedAppSaysSoAndKeepsRetrying() {
        val statuses = mutableListOf<LinkStatus>()
        val connector = FakeConnector { _, emit -> emit(Event.Closed(OUTDATED, "outdated")) }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 2), onStatus = { statuses += it }).run()
        }
        assertEquals(listOf(LinkStatus.OUTDATED, LinkStatus.OUTDATED), statuses)
        assertEquals(
            LinkStatus.CORE_OUTDATED to LinkStatus.OUTDATED,
            outdated("update the app (protocol 1)") to outdated("update the app (protocol 99.0.0)"),
        )
        assertEquals(2, connector.sockets.size)
    }

    @Test
    fun signedOutClearsEverything() {
        val cleared = mutableListOf<String>()
        var hooks = 0
        val sessions =
            object : Sessions {
                override fun load() = session(expiresAt = 0)

                override fun saveIf(expected: String, session: Session) = true

                override fun clearIf(refreshToken: String) {
                    cleared += refreshToken
                }
            }
        link(
                sessions,
                FakeConnector { _, _ -> error("no connection expected") },
                Sleeps(limit = 1),
                refresh = { throw HostedError("refresh_token_not_found", 400, true) },
                onSignedOut = { hooks++ },
            )
            .run()
        assertEquals(listOf("refresh-1"), cleared)
        assertEquals(1, hooks)
    }

    @Test
    fun transientRefreshFailuresAreRetriedWithBackoff() {
        val failures =
            ArrayDeque(
                listOf<Exception>(
                    HostedError("timeout", 408, false),
                    HostedError("over_request_rate_limit", 429, true),
                    HostedError("http_error", 503, false),
                    IOException("offline"),
                )
            )
        val sessions = FakeSessions(session(expiresAt = 0))
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(1000, "done"))
        }
        val sleeps = Sleeps(limit = 5)
        assertThrows(InterruptedException::class.java) {
            link(
                    sessions,
                    connector,
                    sleeps,
                    refresh = {
                        failures.removeFirstOrNull()?.let { throw it }
                        session("access-2", "refresh-2")
                    },
                )
                .run()
        }
        assertEquals(listOf(1_000L, 2_000, 4_000, 8_000, 1_000), sleeps.made) // the welcome of the fifth attempt resets
        assertEquals(1, connector.sockets.size)
        assertEquals("refresh-2", sessions.stored!!.refreshToken)
    }

    @Test
    fun aRefreshThatFailedOnceAndThenWorkedIsConnectedAgain() {
        val statuses = mutableListOf<Pair<LinkStatus, Boolean>>()
        val outbox = Outbox()
        val failures = ArrayDeque(listOf<Exception>(IOException("offline")))
        val connector =
            FakeConnector(
                onSend = { text, emit -> if (text.contains("\"auth\"")) emit(Event.Closed(1000, "done")) },
                attempt = { _, emit -> emit(Event.Text(WELCOME)) },
            )
        assertFalse(outbox.connected)
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session(expiresAt = NOW + REFRESH_MARGIN_SECONDS + 1)),
                    connector,
                    Sleeps(limit = 1),
                    outbox = outbox,
                    onStatus = { statuses += it to outbox.connected },
                    refresh = {
                        failures.removeFirstOrNull()?.let { throw it }
                        session("access-2", "refresh-2")
                    },
                )
                .run()
        }
        // The second value: the outbox takes messages. It does whenever the status says connected, and all through the
        // failed refresh.
        assertEquals(
            listOf(
                LinkStatus.CONNECTED to true,
                LinkStatus.CONNECTING to true,
                LinkStatus.CONNECTED to true,
                LinkStatus.CONNECTING to false,
            ),
            statuses,
        )
        assertEquals(1, connector.sockets.size)
    }

    @Test
    fun refreshFailureLogsKindOnly() {
        val logs = mutableListOf<String>()
        val attempts = ArrayDeque(listOf<Exception>(IllegalStateException("eyJsecret"), InterruptedException()))
        val connector = FakeConnector { _, emit -> emit(Event.Text(WELCOME)) }
        // Fresh enough for the hello; the refresh comes during the connection, fails, and then the run is stopped.
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session(expiresAt = NOW + REFRESH_MARGIN_SECONDS + 1)),
                    connector,
                    Sleeps(limit = 1),
                    log = { logs += it },
                    refresh = { throw attempts.removeFirst() },
                )
                .run()
        }
        assertTrue(logs.toString(), logs.any { it.contains("token refresh failed: IllegalStateException") })
        assertTrue(logs.toString(), logs.none { it.contains("eyJ") })
    }

    @Test
    fun noStoredSessionMeansSignedOut() {
        val connector = FakeConnector { _, _ -> error("no connection expected") }
        link(FakeSessions(null), connector, Sleeps(limit = 1)).run()
        assertTrue(connector.sockets.isEmpty())
    }

    @Test
    fun onlyADefiniteRefusalIsDead() {
        for (status in listOf(400, 401, 403, 404, 422)) assertTrue(
            status.toString(),
            HostedError("x", status, true).dead,
        )
        for (status in listOf(null, 408, 429, 500, 503)) assertFalse(
            status.toString(),
            HostedError("x", status, true).dead,
        )
    }

    @Test
    fun aTapMadeWhileDisconnectedAndStateChangesGoOutAfterTheFullState() {
        val outbox =
            Outbox().apply {
                update(State(screenOn = true))
                send(Fcm("token-1"))
            }
        val connector =
            FakeConnector(
                onSend = { text, emit ->
                    if (text.contains("\"screen_on\":true")) outbox.update(State(screenOn = true, locked = true))
                    if (text.contains("\"fcm\"")) emit(Event.Closed(1000, "done"))
                },
                attempt = { _, emit -> emit(Event.Text(WELCOME)) },
            )
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 1), outbox = outbox).run()
        }
        val sent = connector.sockets[0].sent.map { wire.decodeFromString(DeviceMessage.serializer(), it) }
        assertEquals(listOf(State(screenOn = true), State(locked = true), Fcm("token-1")), sent.drop(1))
        assertNull(outbox.peek())
    }

    @Test
    fun firstFlagOnlyOncePerConnection() {
        val notify = java.io.File(System.getProperty("clark.samples")!!, "notify.json").readText()
        val flags = mutableListOf<Boolean>()
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Text(notify))
            emit(Event.Text(notify))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 2), onNotify = { _, first -> flags += first }).run()
        }
        assertEquals(listOf(true, false, true, false), flags)
    }

    @Test
    fun aFailedFirstDrawLeavesTheNextStateFirst() {
        val notify = java.io.File(System.getProperty("clark.samples")!!, "notify.json").readText()
        val flags = mutableListOf<Boolean>()
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Text(notify))
            emit(Event.Text(notify))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session()),
                    connector,
                    Sleeps(limit = 1),
                    onNotify = { _, first ->
                        flags += first
                        if (flags.size == 1) error("draw failed")
                    },
                )
                .run()
        }
        assertEquals(listOf(true, true), flags)
    }

    @Test
    fun helloNamesTheCapabilitiesAndTheQueue() {
        val outbox = Outbox()
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 1), outbox = outbox).run()
        }
        val hello = wire.decodeFromString(DeviceMessage.serializer(), connector.sockets[0].sent[0]) as Hello
        assertEquals(listOf("voice", "control"), hello.capabilities)
        assertEquals(outbox.queue, hello.queue)
        assertNull(hello.hardwareId)
    }

    @Test
    fun anAckTrimsTheOutboxAndWhatIsNotAckedGoesAgainAfterAReconnect() {
        val outbox =
            Outbox().apply {
                send { ReadCritical(it, "e0") }
                send { ReadCritical(it, "e1") }
            }
        val connector =
            FakeConnector(
                onSend = { _, _ -> },
                attempt = { n, emit ->
                    emit(Event.Text(WELCOME))
                    if (n == 1) emit(Event.Text("""{"type":"ack","seq":1}""")) // only the first is acked
                    emit(Event.Closed(1001, "going away"))
                },
            )
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 2), outbox = outbox).run()
        }
        assertEquals(listOf("Hello", "State", "ReadCritical", "ReadCritical"), sentTypes(connector.sockets[0]))
        assertEquals(listOf("Hello", "State", "ReadCritical"), sentTypes(connector.sockets[1]))
        assertEquals(
            listOf(1, 2),
            connector.sockets[0].sent.drop(2).map {
                Json.parseToJsonElement(it).jsonObject.getValue("seq").jsonPrimitive.content.toInt()
            },
        )
    }

    @Test
    fun welcomeWithOtherIdAdopted() {
        val adopted = mutableListOf<String>()
        val connector = FakeConnector { _, emit ->
            emit(Event.Text("""{"type":"welcome","device_id":"earlier-row"}"""))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(
                    FakeSessions(session()),
                    connector,
                    Sleeps(limit = 2),
                    hardwareId = "android-id-1",
                    onAdopted = { adopted += it },
                )
                .run()
        }
        assertEquals(
            listOf("earlier-row"),
            adopted,
        ) // stored once; the same id on the next welcome is not another change
        val hellos = connector.sockets.map { wire.decodeFromString(DeviceMessage.serializer(), it.sent[0]) as Hello }
        assertEquals(listOf("device-1", "earlier-row"), hellos.map { it.deviceId })
        assertEquals("android-id-1", hellos[0].hardwareId)
        assertEquals(listOf("Hello", "State"), sentTypes(connector.sockets[0]))
    }

    @Test
    fun anAdoptedIdIsUsedAgainEvenWhenStoringItFails() {
        val connector = FakeConnector { _, emit ->
            emit(Event.Text("""{"type":"welcome","device_id":"earlier-row"}"""))
            emit(Event.Closed(1001, "going away")) // the second connection must end too
        }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 2), onAdopted = { throw IOException("disk full") })
                .run()
        }
        val ids =
            connector.sockets.map { (wire.decodeFromString(DeviceMessage.serializer(), it.sent[0]) as Hello).deviceId }
        assertEquals(listOf("device-1", "earlier-row"), ids)
    }

    @Test
    fun anOutdatedProtocolCloseIsLoggedOnceAndRetried() {
        val logs = mutableListOf<String>()
        val sleeps = Sleeps(limit = 3)
        val connector = FakeConnector { _, emit -> emit(Event.Closed(4426, "update the app (protocol 99.0.0)")) }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, sleeps, log = { logs += it }).run()
        }
        assertEquals(listOf(1_000L, 2_000, 4_000), sleeps.made)
        assertEquals(1, logs.size)
        assertTrue(logs[0], logs[0].contains("another protocol: update the app (protocol 99.0.0)"))
    }

    @Test
    fun aContractViolationIsLoggedWithoutTheServersText() {
        val logs = mutableListOf<String>()
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Text("""{"type":"notify","state":{"secret":"the owner's private text"}}"""))
        }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 1), log = { logs += it }).run()
        }
        assertEquals(1, logs.size)
        assertFalse(logs[0], logs[0].contains("private"))
    }

    @Test
    fun aStopDuringARefreshEndsTheRunWithoutLoggingAFailure() {
        val logs = mutableListOf<String>()
        val connector = FakeConnector { _, emit -> emit(Event.Text(WELCOME)) }
        try {
            assertThrows(InterruptedException::class.java) {
                link(
                        FakeSessions(session(expiresAt = NOW + REFRESH_MARGIN_SECONDS + 1)),
                        connector,
                        Sleeps(limit = 1),
                        refresh = {
                            Thread.currentThread().interrupt()
                            throw java.io.InterruptedIOException("interrupted")
                        },
                        log = { logs += it },
                    )
                    .run()
            }
        } finally {
            Thread.interrupted() // the flag must not reach the next test
        }
        assertEquals(emptyList<String>(), logs)
    }

    @Test
    fun aDeadSessionEndsTheRunEvenWhenItCannotBeCleared() {
        val sessions =
            object : Sessions {
                override fun load() = session(expiresAt = 0)

                override fun saveIf(expected: String, session: Session) = true

                override fun clearIf(refreshToken: String) = throw IOException("keystore")
            }
        link(
                sessions,
                FakeConnector { _, _ -> error("no connection expected") },
                Sleeps(limit = 1),
                refresh = { throw HostedError("refresh_token_not_found", 400, true) },
            )
            .run()
    }

    @Test
    fun newSignInDuringRefreshWins() {
        val sessions = FakeSessions(session(expiresAt = 0))
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(1000, "done"))
        }
        val spent = mutableListOf<String>()
        assertThrows(InterruptedException::class.java) {
            link(
                    sessions,
                    connector,
                    Sleeps(limit = 2),
                    refresh = { old ->
                        spent += old
                        if (old == "refresh-1") { // the owner signs in again while this refresh is in flight
                            sessions.stored = session("access-new", "refresh-new", expiresAt = 0)
                            session("access-2", "refresh-2")
                        } else session("access-3", "refresh-3")
                    },
                )
                .run()
        }
        assertEquals(listOf("refresh-1", "refresh-new"), spent)
        assertEquals("refresh-3", sessions.stored!!.refreshToken)
        assertEquals(
            "access-3",
            (wire.decodeFromString(DeviceMessage.serializer(), connector.sockets[0].sent[0]) as Hello).token,
        )
    }

    @Test
    fun transientLoadErrorKeepsRetrying() {
        var loads = 0
        val sessions =
            object : Sessions {
                override fun load(): Session? = if (loads++ == 0) throw IOException("busy") else session()

                override fun saveIf(expected: String, session: Session) = true

                override fun clearIf(refreshToken: String) {}
            }
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(1000, "done"))
        }
        assertThrows(InterruptedException::class.java) { link(sessions, connector, Sleeps(limit = 2)).run() }
        assertEquals(1, connector.sockets.size)
    }

    /** What a new process over `file` sends on its next connection. */
    private fun unsent(file: java.io.File) = Outbox(file).takeUnsent().map { it.seq }

    private fun outboxFile() =
        java.io
            .File(java.nio.file.Files.createTempDirectory("outbox").toFile().also { it.deleteOnExit() }, "outbox.json")
            .also { it.deleteOnExit() }

    @Test
    fun outboxSurvivesRestart() {
        val file = outboxFile()
        val first =
            Outbox(file).apply {
                send { ReadCritical(it, "e0") }
                send { ReadCritical(it, "e1") }
            }
        val again = Outbox(file) // the process restarted
        assertEquals(first.queue, again.queue)
        assertEquals(listOf(1, 2), unsent(file))
        again.send { ReadCritical(it, "e2") }
        assertEquals(listOf(1, 2, 3), unsent(file)) // numbering goes on
        val connector = FakeConnector { _, emit ->
            emit(Event.Text(WELCOME))
            emit(Event.Closed(1001, "going away"))
        }
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 1), outbox = again).run()
        }
        assertEquals(
            listOf("Hello", "State", "ReadCritical", "ReadCritical", "ReadCritical"),
            sentTypes(connector.sockets[0]),
        )
        assertEquals(
            first.queue,
            (wire.decodeFromString(DeviceMessage.serializer(), connector.sockets[0].sent[0]) as Hello).queue,
        )
    }

    @Test
    fun fileResultsStayInMemoryAndNeverReachTheOutboxFile() {
        val file = outboxFile()
        val box =
            Outbox(file).apply {
                send { ReadCritical(it, "e0") }
                send { FileResult(it, "r1", true, JsonObject(mapOf("text" to JsonPrimitive("secret contents"))), null) }
                send { ReadCritical(it, "e1") }
            }
        val stored = file.readText()
        assertFalse(stored.contains("file_result") || stored.contains("secret contents"))
        assertEquals(listOf(1, 2, 3), box.takeUnsent().map { it.seq }) // still sent from memory
        assertEquals(listOf(1, 3), unsent(file)) // a restart loses it; the numbering goes on
    }

    @Test
    fun ackTrims() {
        val file = outboxFile()
        val box =
            Outbox(file).apply {
                send { ReadCritical(it, "e0") }
                send { ReadCritical(it, "e1") }
            }
        box.ack(1)
        assertEquals(listOf(2), unsent(file)) // the trim was stored
        box.ack(5)
        assertEquals(emptyList<Int>(), unsent(file))
        Outbox(file).send { s -> ReadCritical(s, "e2") }
        assertEquals(listOf(3), unsent(file)) // never 1 again
    }

    @Test
    fun anUnreadableOutboxFileStartsANewQueue() {
        val file = outboxFile()
        val old = Outbox(file).apply { send { ReadCritical(it, "e0") } }
        file.writeText("not json")
        val logged = mutableListOf<String>()
        val fresh = Outbox(file) { logged += it }
        assertEquals(emptyList<Int>(), fresh.takeUnsent().map { it.seq })
        assertTrue(fresh.queue != old.queue)
        assertEquals(1, logged.size)
        assertFalse(logged.single().contains("not json"))
    }

    @Test
    fun twoReadsBothGoOutOnOneConnection() {
        val first = "first-id"
        val second = "second-id"
        val outbox = Outbox().apply { send { ReadCritical(it, first) } }
        val connector =
            FakeConnector(
                onSend = { text, emit ->
                    if (text.contains(first)) { // the owner reads another one
                        outbox.send { ReadCritical(it, second) }
                        emit(
                            Event.Closed(1000, "done")
                        ) // queued after the wake: the second read must be flushed before it
                    }
                },
                attempt = { _, emit -> emit(Event.Text(WELCOME)) },
            )
        assertThrows(InterruptedException::class.java) {
            link(FakeSessions(session()), connector, Sleeps(limit = 1), outbox = outbox).run()
        }
        val reads =
            connector.sockets[0]
                .sent
                .map { wire.decodeFromString(DeviceMessage.serializer(), it) }
                .filterIsInstance<ReadCritical>()
        assertEquals(listOf(first, second), reads.map { it.id })
    }

    @Test
    fun aQueuedStopIsKnownUntilItsAck() {
        var acked = 0
        val box = Outbox().apply { onAck = { acked++ } }
        assertNull(box.stopQueued())
        box.send { EmergencyStop(it, true, "2026-12-09T08:30:00Z") }
        box.send { EmergencyStop(it, false, "2026-12-09T08:31:00Z") }
        assertEquals(false, box.stopQueued()) // the last press counts
        box.ack(2)
        assertNull(box.stopQueued())
        box.ack(2)
        assertEquals(1, acked)
    }

    @Test
    fun onlyAnOutdatedSideHasAnUpdateNotice() {
        assertNull(updateNotice(R.string.connected))
        assertNull(updateNotice(R.string.connecting))
        assertEquals(R.string.outdated, updateNotice(R.string.outdated))
        assertEquals(R.string.core_outdated, updateNotice(R.string.core_outdated))
    }

    @Test
    fun aQueuedMessageThatNoLongerExistsIsDropped() {
        val file = outboxFile()
        Outbox(file).apply {
            send { ReadCritical(it, "e1") }
            send { ReadCritical(it, "e2") }
        }
        file.writeText(file.readText().replaceFirst("read_critical", "read"))
        assertEquals(listOf(2), unsent(file)) // the rest of the queue is kept
    }

    @Test
    fun aSocketGetsNothingOfASignInToAnotherMainPc() {
        val sessions = FakeSessions(session(expiresAt = NOW + REFRESH_MARGIN_SECONDS + 1))
        val connector =
            FakeConnector(
                onSend = { text, emit -> if (text.contains("access-b")) emit(Event.Closed(1000, "done")) },
                attempt = { _, emit -> emit(Event.Text(WELCOME)) },
            )
        val outbox = Outbox()
        assertThrows(InterruptedException::class.java) {
            link(
                    sessions,
                    connector,
                    Sleeps(limit = 2),
                    refresh = { // the owner signs in to b while a's token is refreshed
                        connector.main = "b"
                        sessions.stored = session("access-b", "refresh-b")
                        outbox.leave()
                        outbox.send { ReadCritical(it, "for-b") }
                        session("access-2", "refresh-2")
                    },
                    outbox = outbox,
                )
                .run()
        }
        val (a, b) = connector.sockets
        assertEquals(listOf("Hello", "State"), sentTypes(a)) // no Auth, no message
        val hello = wire.decodeFromString(DeviceMessage.serializer(), b.sent[0]) as Hello
        assertEquals("access-b", hello.token)
    }

    @Test
    fun aNewMainPcGetsNoneOfTheOldQueue() {
        val file = java.io.File.createTempFile("outbox", ".json").apply { delete() }
        val outbox = Outbox(file)
        val old = outbox.queue
        repeat(3) { outbox.send { ReadCritical(it, "old") } }
        outbox.send(Fcm("old"))
        outbox.leave()
        outbox.send { ReadCritical(it, "new") }
        outbox.ack(3) // a late one, of the old Main PC
        assertEquals(listOf("new"), outbox.takeUnsent().map { (it as ReadCritical).id })
        assertNull(outbox.peek())
        assertTrue(outbox.queue != old)
        assertEquals("the file too", outbox.queue, Outbox(file).queue)
        file.delete()
    }
}
