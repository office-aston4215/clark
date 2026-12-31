package com.aston4215.clark.ui.desktop

import java.util.Properties

/**
 * The sign-in project every Clark shares, baked in at build time (build.gradle.kts `baked`) so setup never asks for it:
 * its URL and publishable key. Public values only: secrets are never baked. Blank when the build had none.
 */
object Baked {
    private val props =
        Properties().apply {
            Baked::class.java.getResourceAsStream("/clark-baked.properties")?.use { load(it) }
        }

    val authUrl: String
        get() = props.getProperty("auth_url").orEmpty()

    val publishableKey: String
        get() = props.getProperty("publishable_key").orEmpty()
}
