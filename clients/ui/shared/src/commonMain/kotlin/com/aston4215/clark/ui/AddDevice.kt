package com.aston4215.clark.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.serialization.json.JsonObject

internal enum class NewDevice(val label: String, val steps: List<String>) {
    Phone(
        "Phone",
        listOf(
            "Install Clark on the phone from its .apk file.",
            "Scan the QR code with the phone's camera and open the link.",
            "Sign in with your Clark account.",
        ),
    ),
    Computer(
        "Computer",
        listOf(
            "Install Clark on the computer and choose Device only.",
            "Open Clark and enter the pairing code.",
            "Sign in with your Clark account.",
        ),
    ),
    Watch(
        "Watch",
        listOf(
            "Install Clark on the watch and keep it near the phone.",
            "In Clark on the phone, open Sign-in and permissions from the menu.",
            "Under Watch, sign in for the watch.",
        ),
    ),
}

/** Only the Main PC at [API_HOST] is asked for a typed code; any other is found by its address (the QR code has it). */
private fun byAddress(pair: JsonObject?) = pair?.str("host").let { it != null && it != API_HOST }

/** What the owner types on a device without the QR code: its label and text. */
internal fun typedPairing(pair: JsonObject): Pair<String, String> =
    if (byAddress(pair)) "Address" to pair.str("host").orEmpty()
    else "Pairing code" to pair.str("code").orEmpty().chunked(3).joinToString(" ")

internal fun NewDevice.stepsFor(pair: JsonObject?): List<String> =
    if (!byAddress(pair)) steps
    else steps.map { it.replace("enter the pairing code", "enter the address under Advanced") }

/** The device that came online since the dialog opened; [before]: the ids that were online then. */
internal fun arrived(devices: List<JsonObject>, before: Set<String?>): JsonObject? = devices.firstOrNull {
    online(it) && it.str("id") !in before
}

/**
 * "Add device" (board E-44): a pairing code (op `pairing.start`) as a QR code and as digits, and what became of it. The
 * code tells the new device where the Main PC is; it signs in by itself.
 */
@Composable
internal fun AddDeviceDialog(
    client: UiClient,
    devices: List<JsonObject>,
    kind: NewDevice = NewDevice.Phone,
    onDismiss: () -> Unit,
) {
    var kind by remember { mutableStateOf(kind) }
    var pair by remember { mutableStateOf<JsonObject?>(null) }
    var state by remember { mutableStateOf<String?>(null) } // null: the code is live; used, ended
    var problem by remember { mutableStateOf<String?>(null) }
    var round by remember { mutableIntStateOf(0) }
    val before = remember { devices.filter(::online).map { it.str("id") }.toSet() }
    LaunchedEffect(round) {
        pair = null
        state = null
        problem = null
        val started = client.call("pairing.start")
        if (!started.ok) {
            problem =
                if (started.code == "invalid") "Update Clark on the Main PC to create pairing codes."
                else started.message ?: started.code
            return@LaunchedEffect
        }
        pair = started.data
        state = client.awaited("pairing.wait", args("code" to started.data?.str("code"))).data?.str("state") ?: "ended"
    }
    val live = state == null
    val new = arrived(devices, before)
    val coded = kind != NewDevice.Watch
    Dialog(
        "Add device",
        onDismiss,
        600.dp,
        buttons = {
            when {
                new != null -> Status("${new.str("name")} is connected", ok = true)
                !coded -> Status("Waiting for the watch…")
                problem != null -> Status("")
                state == "used" -> Status("Code accepted")
                state == "ended" -> Status("The code is no longer valid.")
                else -> Status(if (kind == NewDevice.Phone) "Waiting for the phone…" else "Waiting for the computer…")
            }
            if (coded && new == null && (!live || problem != null)) Btn("New code", { round++ })
            Btn("Done", onDismiss)
        },
    ) {
        ChoiceChips(NewDevice.entries.map { it to it.label }, kind) { kind = it }
        val qr = pair?.str("link")?.takeIf { kind == NewDevice.Phone && live }
        if (isPhone()) {
            if (qr != null) QrImage(qr, Modifier.align(Alignment.CenterHorizontally).size(200.dp))
            Steps(kind, pair, live)
        } else
            Row(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s22)) {
                if (qr != null) QrImage(qr, Modifier.size(200.dp))
                Steps(kind, pair, live)
            }
        if (coded) problem?.let { ErrorBox(it) }
    }
}

@Composable
private fun RowScope.Status(text: String, ok: Boolean = false) =
    Row(
        Modifier.weight(1f).align(Alignment.CenterVertically),
        Arrangement.spacedBy(Space.s8),
        Alignment.CenterVertically,
    ) {
        if (text.isNotEmpty()) Dot(if (ok) C.ok else C.fg4)
        Text(text, style = T.bodySm, color = C.fg3)
    }

/** The numbered steps, then the code in digits while it is live. */
@Composable
private fun Steps(kind: NewDevice, pair: JsonObject?, live: Boolean) =
    Column(Modifier.fillMaxWidth(), Arrangement.spacedBy(Space.s8)) {
        kind.stepsFor(pair).forEachIndexed { i, step ->
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s8)) {
                Text(
                    "${i + 1}.",
                    Modifier.width(14.dp),
                    style = T.body.copy(fontWeight = FontWeight.SemiBold),
                    color = C.fg,
                )
                Text(step, style = T.body, color = C.fg)
            }
        }
        if (kind == NewDevice.Watch || pair?.str("code") == null || !live) return@Column
        val (label, typed) = typedPairing(pair)
        val address = byAddress(pair)
        Row(
            Modifier.padding(top = Space.s8)
                .fillMaxWidth()
                .background(C.tint2, RoundedCornerShape(Radius.cardSm))
                .padding(horizontal = Space.s14, vertical = Space.s12),
            Arrangement.spacedBy(Space.s12),
            Alignment.CenterVertically,
        ) {
            if (!address) Icon(I.key, 16.dp, C.fg3)
            Column {
                Text(label, style = T.meta, color = C.fg3)
                Text(
                    typed,
                    style =
                        if (address) T.mono
                        else T.title3.num.copy(fontWeight = FontWeight.Medium, letterSpacing = 2.sp),
                    color = C.fg,
                )
            }
        }
        Text(
            if (address) "Enter this under Advanced on the new device."
            else "Valid for 10 minutes and one device. The code grants no access.",
            style = T.meta,
            color = C.fg4,
        )
    }
