package com.aston4215.clark.voice

import android.service.voice.VoiceInteractionService

/**
 * Makes Clark selectable as the phone's default digital assistant (Settings, Apps, Default apps, Digital assistant app;
 * `res/xml/voice_interaction.xml`). Being the assistant is what lets the link service open the microphone while no
 * activity is visible (the foreground-service background-start exemption for the app that provides the
 * VoiceInteractionService; docs/research/android-assistant-mic.md). It does nothing else itself.
 */
class ClarkVoiceService : VoiceInteractionService()
