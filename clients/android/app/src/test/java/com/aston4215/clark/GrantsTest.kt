package com.aston4215.clark

import android.content.pm.PackageInstaller
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class GrantsTest {
    @Test
    fun restrictedSettingsApplyToAFileInstallUntilBothAreAllowed() {
        val file = PackageInstaller.PACKAGE_SOURCE_DOWNLOADED_FILE
        assertTrue(restrictedApplies(file, accessibility = false, notifications = true))
        assertTrue(
            restrictedApplies(PackageInstaller.PACKAGE_SOURCE_LOCAL_FILE, accessibility = true, notifications = false)
        )
        assertFalse(restrictedApplies(file, accessibility = true, notifications = true))
        assertFalse(
            restrictedApplies(PackageInstaller.PACKAGE_SOURCE_UNSPECIFIED, accessibility = false, notifications = false)
        ) // adb
    }

    @Test
    fun anApproximateLocationIsNotEnoughForHome() {
        assertEquals("Knowing when you are home", locationWhy(background = false, precise = false))
        assertEquals("Knowing when you are home", locationWhy(background = true, precise = true))
        assertTrue("precise" in locationWhy(background = true, precise = false))
    }
}
