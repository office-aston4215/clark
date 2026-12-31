package com.aston4215.clark.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.unit.dp
import kotlinx.serialization.json.JsonArray
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive

// The logins Clark types during Device Use: the list, and the window that adds or changes one.

@Composable
internal fun Credentials(page: DevicePage, view: JsonObject, top: Boolean) = Listed {
    val all = view.rows("credentials")
    if (all.isEmpty()) Nothing("No credentials. A credential is a login that Clark types during Device Use.")
    all.forEachIndexed { i, c ->
        key(c.str("name")) {
            val name = c.str("name").orEmpty()
            GlyphRow(I.key, credentialTitle(name), credentialLine(c), top || i > 0) {
                Btn("Edit", { page.edit = name }, size = BtnSize.Row, on = name)
            }
        }
    }
}

/** The window of [DevicePage.edit]: a new credential, or new values and bindings of one. */
@Composable
internal fun CredentialEditor(page: DevicePage, view: JsonObject) {
    val edit = page.edit ?: return
    val all = view.rows("credentials")
    val old = if (edit == "") null else all.firstOrNull { it.str("name") == edit }
    if (edit != "" && old == null) {
        LaunchedEffect(Unit) { page.edit = null }
        return
    } // removed meanwhile, elsewhere
    key(edit) { CredentialForm(page, all.mapNotNull { it.str("name") }, strings(view, "apps"), old) }
}

/** An empty value of an [old] one stays as it is. Values only ever leave sealed. */
@Composable
private fun CredentialForm(page: DevicePage, names: List<String>, known: List<String>, old: JsonObject?) {
    val apps = remember { Entries(old?.let { strings(it, "apps") }.orEmpty(), ::appOf) }
    val sites = remember { Entries(old?.let { strings(it, "sites") }.orEmpty(), ::hostOf) }
    var typedName by remember { mutableStateOf("") }
    var user by remember { mutableStateOf("") }
    var password by remember { mutableStateOf("") }
    val hasCode = old != null && "totp" in strings(old, "parts")
    var code by remember { mutableStateOf(hasCode) }
    var seed by remember { mutableStateOf("") }

    val values = listOf("user" to user, "password" to password, "totp" to seed).filter { it.second.isNotEmpty() }
    val own = typedName.trim()
    val badName = own.isNotEmpty() && !CREDENTIAL.matches(own)
    val taken = own in names
    val bound = (apps.all + sites.all).isNotEmpty() || apps.typed.isNotBlank() || sites.typed.isNotBlank()
    val ready =
        if (old != null) true
        else values.isNotEmpty() && (bound || own.isNotEmpty()) && !badName && !taken && (!code || seed.isNotEmpty())
    fun save() {
        if (!ready || page.ops.busy || !apps.add() || !sites.add()) return
        val name = old?.str("name") ?: own.ifEmpty { credentialName(sites.all, apps.all, names) }
        val sealed = values.associate { (k, v) -> k to (page.ops.secret(v) ?: return) }
        fun list(entries: Entries) = JsonArray(entries.all.map(::JsonPrimitive))
        page.ops.run(
            if (old != null) "cred.edit" else "cred.add",
            JsonObject(args("name" to name, "apps" to list(apps), "sites" to list(sites)) + sealed),
            toast = if (old != null) "Saved" else "Added",
        ) {
            page.edit = null
        }
    }
    val remove: (() -> Unit)? =
        old?.str("name")?.let { n ->
            {
                page.asking =
                    Ask(
                        "Remove ${credentialTitle(n)}?",
                        "It is deleted from the Main PC. Clark can no longer type it.",
                        "Remove",
                    ) {
                        page.edit = null
                        page.ops.run("cred.rm", args("name" to n), toast = "Removed")
                    }
            }
        }
    val phone = isPhone()
    val unchanged = if (old == null) "" else "Unchanged"
    val form: @Composable () -> Unit = {
        val find = apps.typed.trim()
        EntryField(
            "Apps",
            apps,
            "Search or type an app",
            "An app is a program file (excel.exe) or an Android package (com.example.app).",
            "The program file on Windows (excel.exe), the package on Android (com.example.app).",
            known.filter { find.isEmpty() || it.contains(find, ignoreCase = true) }.take(SUGGESTED),
            ::appWord,
        )
        EntryField(
            "Sites",
            sites,
            "example.com",
            "A site is a host name, such as example.com.",
            "Clark types the login only in these apps and on these sites, their subdomains included.",
        )
        val userField: @Composable (Modifier) -> Unit = {
            Input(
                user,
                { user = it },
                it,
                "Email or user name",
                unchanged.ifEmpty { "me@example.com" },
                field = Field.Email,
                last = false,
                onSubmit = ::save,
            )
        }
        val passwordField: @Composable (Modifier) -> Unit = {
            Input(password, { password = it }, it, "Password", unchanged, secret = true, onSubmit = ::save)
        }
        if (phone) {
            userField(Modifier.fillMaxWidth())
            passwordField(Modifier.fillMaxWidth())
        } else
            Row(horizontalArrangement = Arrangement.spacedBy(Space.s12)) {
                userField(Modifier.weight(1f))
                passwordField(Modifier.weight(1f))
            }
        // a stored setup key can be replaced, not taken out of the credential
        if (!hasCode)
            Column(verticalArrangement = Arrangement.spacedBy(Space.s8)) {
                ChoiceCard("No one-time code", null, !code) {
                    code = false
                    seed = ""
                }
                ChoiceCard("One-time code (TOTP)", "Codes are generated from the service's setup key", code) {
                    code = true
                }
            }
        if (code)
            Input(
                seed,
                { seed = it },
                Modifier.fillMaxWidth(),
                "One-time code (TOTP) setup key",
                unchanged.ifEmpty { "Setup key or otpauth:// address" },
                secret = true,
                onSubmit = ::save,
            )
        if (old != null) FormPart("Agents with access") { WhoMay(old, "Change") }
        else Quiet("No agent has access to a new credential until you grant it on the Agents page.", lines = 3)
        Fold("Advanced") {
            if (old != null) FormPart("Internal name") { Plain(old.str("name").orEmpty()) }
            else
                Input(
                    typedName,
                    { typedName = it },
                    Modifier.fillMaxWidth(),
                    "Internal name",
                    if (bound) credentialName(sites.all, apps.all, names) else "Derived from the site or app",
                    onSubmit = ::save,
                )
            Wrong("Use lower-case letters, digits, dots, dashes and underscores.".takeIf { badName })
            Wrong("This name is already in use.".takeIf { taken })
        }
        SealedNote("Encrypted on this device and stored on the Main PC. The values cannot be read back.")
        ProblemLine(page.ops.problem)
    }
    val title = if (old == null) "Add credential" else "Edit ${credentialTitle(old.str("name").orEmpty())}"
    val action = if (old == null) "Add" else "Save"
    if (phone)
        Column(Modifier.fillMaxSize()) {
            Box(Modifier.padding(horizontal = Space.s16)) { PhoneBack({ page.edit = null }) { PageHeader(title) } }
            Column(
                Modifier.weight(1f)
                    .verticalScroll(rememberScrollState())
                    .padding(horizontal = Space.s16, vertical = Space.s12),
                Arrangement.spacedBy(Space.s16),
            ) {
                form()
            }
            Box(Modifier.fillMaxWidth().hairline().padding(Space.s16)) {
                FormButtons(page, action, ready, ::save, remove)
            }
        }
    else
        Dialog(
            title,
            { page.edit = null },
            560.dp,
            buttons = {
                if (remove != null) {
                    Btn("Remove", remove, Modifier.flushStart(), kind = Kind.QuietDanger)
                    Spacer(Modifier.weight(1f))
                }
                Btn("Cancel", { page.edit = null })
                Btn(action, ::save, kind = Kind.Primary, enabled = ready && !page.ops.busy)
            },
        ) {
            form()
        }
}

private const val SUGGESTED = 5

/** A row of a shared list: its glyph, a title over what it is, and its buttons. */
@Composable
internal fun GlyphRow(
    glyph: Glyph,
    title: String,
    sub: String,
    line: Boolean,
    modifier: Modifier = Modifier,
    buttons: @Composable () -> Unit,
) =
    Row(
        modifier.fillMaxWidth().hairline(line).padding(vertical = Space.s10),
        Arrangement.spacedBy(Space.s14),
        Alignment.CenterVertically,
    ) {
        Icon(glyph, 16.dp, C.fg3)
        Column(Modifier.weight(1f)) {
            Plain(title)
            Quiet(sub, lines = 3)
        }
        buttons()
    }
