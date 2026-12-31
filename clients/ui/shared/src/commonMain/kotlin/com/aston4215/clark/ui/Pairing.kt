package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier

// "Connect to the Main PC", before the sign-in of a new computer or phone. A pairing code tells only where the Main PC
// is; the sign-in after it is the same as ever.

private val HOST = Regex("""([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9](:\d{1,5})?""")

// ponytail: stored addresses only name it; delete it once every device runs a version with the new one
private const val OLD_API_HOST = "clark-api.aston4215.com"

/** The paths of a Main PC that may follow its address, and the ten characters that belong to one (worker/clark-hub). */
private val PATHS = setOf("", "devices", "ui", "hooks")
private val ACCOUNT = Regex("[a-z2-7]{10}")

/**
 * The Main PC's hostname in what was typed, scanned or answered: a hostname, or a wss:// or https:// address of one.
 * Many Main PCs may share a hostname: the ten characters that tell them apart stay with it, and any other path is
 * refused, for it would lead to somebody else's. Null for anything else (ws://, http://, an IP address, a user before
 * the host): the session's token travels only encrypted, to a name a certificate vouches for.
 */
fun mainHost(text: String): String? {
    val address = text.trim().lowercase()
    val rest = address.removePrefix("wss://").removePrefix("https://")
    val parts = rest.substringBefore('?').substringBefore('#').split('/')
    if (parts[0] == OLD_API_HOST) return API_HOST
    val host = parts[0].takeIf { it.length <= 253 && HOST.matches(it) } ?: return null
    val first = parts.getOrElse(1) { "" }
    return if (ACCOUNT.matches(first)) "$host/$first" else host.takeIf { first in PATHS }
}

/** What the lookup of a code found: the Main PC's host, or why not. */
class PairAnswer(val host: String?, val problem: String? = null, val wrongCode: Boolean = false)

/** Asks the Clark at [host] whether [code] is its pairing code. */
expect suspend fun findMainPc(host: String, code: String): PairAnswer

/** The answer of [host] in words; [error]: the refusal it named, null when Clark did not answer. */
internal fun pairAnswer(host: String, status: Int, found: String?, error: String?): PairAnswer =
    when {
        status == 200 && found != null ->
            mainHost(found)?.let { PairAnswer(it) } ?: PairAnswer(null, "$host gave an address that is not valid.")
        error == "too_many" -> PairAnswer(null, "Too many attempts. Wait 10 minutes, or use the address in Advanced.")
        error == "unknown_code" ->
            PairAnswer(null, "The code is wrong or expired. Create a new one on the Main PC.", wrongCode = true)
        status == 404 ->
            PairAnswer(
                null,
                "$host does not support pairing codes. Update Clark there, or use the address in Advanced.",
            )
        else -> PairAnswer(null, "The Main PC did not answer at $host. Check that it is on.")
    }

/**
 * The step's fields. [host]: whom the code is asked of, the app's own or the one of a scanned QR code. [saved]: the
 * Main PC this device signed in to before. Any other host but the app's own is used only once the owner confirmed it
 * ([ask]).
 */
class PairForm(val host: String = API_HOST, code: String = "", private val saved: String = API_HOST) {
    var code by mutableStateOf(code)
    var address by mutableStateOf(host)
    var busy by mutableStateOf(false)
    var problem by mutableStateOf<String?>(null)
    var wrongCode by mutableStateOf(false)
    /** The host found or typed that waits for the owner's word. */
    var ask by mutableStateOf<String?>(null)

    private fun known(found: String?): String? {
        if (found == null || found == API_HOST || found == saved) return found
        ask = found
        return null
    }

    /** The host the code leads to; null with [problem] set when there is none, or with [ask] set. */
    suspend fun find(): String? {
        if (busy || code.length != 6) return null
        busy = true
        problem = null
        wrongCode = false
        try {
            val answer = findMainPc(host, code)
            problem = answer.problem
            wrongCode = answer.wrongCode
            if (wrongCode) code = ""
            return known(answer.host)
        } finally {
            busy = false
        }
    }

    /** The host typed under Advanced; null with [problem] set when it is none, or with [ask] set. */
    fun typed(): String? =
        known(mainHost(address)).also {
            wrongCode = false
            problem = if (it == null && ask == null) "Enter a hostname or a wss:// address." else null
        }
}

const val PAIR_TITLE = "Connect to the Main PC"
const val PAIR_LEAD = "On the Main PC, open Devices and select Add device."

/**
 * The code, what was refused, and the address typed by hand under Advanced. [find], [use]: the two ways on. [confirmed]
 * gets a host that is neither the app's own nor signed in to before, once the owner chose it.
 */
@Composable
fun PairFields(form: PairForm, find: () -> Unit, use: () -> Unit, confirmed: (String) -> Unit) {
    form.ask?.let { host ->
        ConfirmHost(host, { form.ask = null }) {
            form.ask = null
            confirmed(host)
        }
    }
    Column(Modifier.fillMaxWidth(), verticalArrangement = Arrangement.spacedBy(Space.s16)) {
        FormPart("Pairing code", help = "The 6 digits shown in Add device. The sign-in follows.") {
            CodeCells(
                form.code,
                { code ->
                    val done = code.length == 6 && code != form.code
                    if (!form.busy) form.code = code
                    if (done) find()
                },
                error = form.wrongCode && form.code.isEmpty(),
            )
        }
        form.problem?.let { ErrorBox(it) }
        Fold("Advanced") {
            Input(
                form.address,
                { form.address = it },
                Modifier.fillMaxWidth(),
                label = "Main PC's address",
                mono = true,
                enabled = !form.busy,
            )
            Btn("Use this address", use, enabled = !form.busy && form.address.isNotBlank())
        }
    }
}

/** The longest hostname that fits the button whole: a cut one would hide where it ends, which is what counts. */
private const val HOST_ON_BUTTON = 26

/** Anyone can make a QR code, and the session of the sign-in that follows is shown to the host it names. */
@Composable
private fun ConfirmHost(host: String, cancel: () -> Unit, connect: () -> Unit) =
    Dialog("Connect to another address?", cancel, buttons = { Btn("Cancel", cancel, kind = Kind.Primary) }) {
        DialogText("This is not the app's default address:")
        Text(host, style = T.mono, color = C.fg)
        DialogText(
            "After the sign-in, that address receives access to your Clark account. Continue only if it is your Main PC."
        )
        Btn(
            if (host.length <= HOST_ON_BUTTON) "Connect to $host" else "Connect to this address",
            connect,
            Modifier.fillMaxWidth(),
        )
    }
