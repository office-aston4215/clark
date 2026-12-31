package com.aston4215.clark.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Test

/** The drawables draw the shared mark: their pathData is LOGO_PATH, so the three can never drift apart. */
class LogoPathTest {
    @Test
    fun drawablesCarryTheSharedLogoPath() {
        for (name in listOf("ic_clark", "ic_launcher_foreground")) {
            val xml = File("src/main/res/drawable/$name.xml").readText() // the unit tests run in the app module
            val paths = Regex("""android:pathData="([^"]*)"""").findAll(xml).map { it.groupValues[1] }.toList()
            assertEquals(name, listOf(LOGO_PATH), paths)
        }
    }
}
