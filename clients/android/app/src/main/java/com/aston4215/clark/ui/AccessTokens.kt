package com.aston4215.clark.ui

import com.aston4215.clark.REFRESH_MARGIN_SECONDS
import com.aston4215.clark.link.Session
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.first

/**
 * The access token of the phone's one hosted session: the stored one at start, then each that the device-link loop
 * (`Link.refreshNow`) or a sign-in stored. The UI never refreshes the session itself: a refresh token rotates, and a
 * second refresher would spend it under the link and sign the phone out.
 */
object AccessTokens {
    val latest = MutableStateFlow<Session?>(null)
}

class AndroidTokens(private val deviceId: String) : TokenSource {
    override suspend fun token(): Token {
        val session = AccessTokens.latest.first { it != null && it.expiresAt - REFRESH_MARGIN_SECONDS > nowSeconds() }!!
        return Token(session.accessToken, session.expiresAt, deviceId)
    }
}
