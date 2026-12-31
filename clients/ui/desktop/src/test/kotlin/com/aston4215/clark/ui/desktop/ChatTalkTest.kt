package com.aston4215.clark.ui.desktop

import androidx.compose.runtime.LaunchedEffect
import com.aston4215.clark.ui.App
import com.aston4215.clark.ui.ChatState
import kotlin.test.Test
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject

class ChatTalkTest {
    /**
     * Core reads the feed's items and state apart: a talk that closes between the two is in both, and is drawn once.
     */
    @Test
    fun aTalkThatJustClosedIsNotAlsoTheOpenOne() {
        val both =
            Fixtures(
                edit = { name, text ->
                    if (name == "feed")
                        """{"items": [{"kind": "talk", "id": "talk:t1", "at": "2026-12-20T00:12:00Z",
                "ended_at": "2026-12-20T00:15:10Z", "device": "Main PC", "turns": 6}], "state": {"emergency_stop": false,
                "approvals": [], "call": null, "conversation": {"id": "t1", "device": "Main PC", "since": "2026-12-20T00:12:00Z"}}}"""
                    else text
                }
            )
        shot("win-chat-talk-closing", 1440, 900, settleMs = 1000, fixtures = both) {
            App(it, wide = true)
        } // two rows with one key throw
    }

    /** A message that was not sent stays newest with its old time, so the rows are not in time order. */
    @Test
    fun anApprovalIsDrawnOnceBelowAMessageThatWasNotSent() {
        fun message(id: String, at: String) =
            """{"kind": "message", "id": "$id", "at": "$at", "from": "core", "label": "report", "body": "word $id", "read": true}"""
        val feed =
            Fixtures(
                edit = { name, text ->
                    if (name == "feed")
                        """{"items": [${message("m2", "2026-12-20T05:02:00Z")}, ${message("m1", "2026-12-20T05:01:00Z")}],
                "state": {"emergency_stop": false, "call": null, "conversation": null,
                "approvals": [{"id": "a1", "agent": "mail", "tool": "gmail_send", "summary": "s", "at": "2026-12-20T05:01:30Z"}]}}"""
                    else text
                }
            )
        shot("win-chat-approval-unsent", 1440, 900, settleMs = 1000, fixtures = feed) { // two rows with one key throw
            App(it, wide = true)
            LaunchedEffect(Unit) {
                ChatState.of(it)
                    .outbox
                    .add(
                        Json.parseToJsonElement(
                                """{"kind": "message", "id": "o1", "at": "2026-12-20T04:00:00Z",
                    "from": "owner", "body": "unsent", "refused": "no"}"""
                            )
                            .jsonObject
                    )
            }
        }
    }
}
