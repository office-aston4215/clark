package com.aston4215.clark.notify

import android.app.Application
import android.util.Log
import com.aston4215.clark.BuildConfig
import com.aston4215.clark.Fcm
import com.aston4215.clark.link.LinkService
import com.aston4215.clark.link.MainPc
import com.aston4215.clark.link.Outbox
import com.aston4215.clark.link.signedIn
import com.google.firebase.FirebaseApp
import com.google.firebase.FirebaseOptions
import com.google.firebase.messaging.FirebaseMessagingService
import com.google.firebase.messaging.RemoteMessage

/** Firebase starts from the BuildConfig values (local.properties) instead of a committed google-services.json. */
class ClarkApp : Application() {
    override fun onCreate() {
        super.onCreate()
        MainPc.load(this)
        if (FirebaseApp.getApps(this).isEmpty()) {
            FirebaseApp.initializeApp(
                this,
                FirebaseOptions.Builder()
                    .setApiKey(BuildConfig.FIREBASE_API_KEY)
                    .setApplicationId(BuildConfig.FIREBASE_APP_ID)
                    .setProjectId(BuildConfig.FIREBASE_PROJECT_ID)
                    .setGcmSenderId(BuildConfig.FIREBASE_SENDER_ID)
                    .build(),
            )
        }
        Channels.create(this)
    }
}

/** The notifier's data-only pushes (D-AZ: they reach the phone while the socket is down) and the FCM token. */
class ClarkMessagingService : FirebaseMessagingService() {
    override fun onMessageReceived(message: RemoteMessage) {
        if (!signedIn()) return // signed out: nothing is shown
        val state =
            try {
                pushState(message.data)
            } catch (e: Exception) { // the kind only: the data holds the owner's texts
                Log.w(TAG, "a push that breaks the contract: ${e::class.simpleName}")
                return
            }
        Notifications.show(this, state, full = false)
        // A high-priority push may start the link service (an FGS start exemption); a lowered one may not.
        if (message.priority == RemoteMessage.PRIORITY_HIGH) LinkService.startIfSignedIn(this)
    }

    /**
     * Kept in the outbox until the socket is up; the service also sends the current token whenever it starts.
     * Deprecated since firebase-messaging 25.1.0 for the opt-in Installation-ID registration (`register()`,
     * `onRegistered`); this app stays on the default token registration, which these calls belong to.
     */
    @Suppress("OVERRIDE_DEPRECATION") override fun onNewToken(token: String) = Outbox.open(this).send(Fcm(token))

    private companion object {
        const val TAG = "clark.push"
    }
}
