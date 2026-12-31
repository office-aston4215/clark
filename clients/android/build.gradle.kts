// The one Gradle build of the Android app and the UI modules in ../ui: every plugin version is pinned here, once.
// AGP 9.5 compiles the app's Kotlin itself (built-in Kotlin); the Kotlin plugins' version also sets the Kotlin version.
plugins {
    id("com.android.application") version "9.5.3" apply false
    id("com.android.kotlin.multiplatform.library") version "9.5.3" apply false
    id("org.jetbrains.kotlin.multiplatform") version "2.4.21" apply false
    id("org.jetbrains.kotlin.jvm") version "2.4.21" apply false
    id("org.jetbrains.kotlin.plugin.compose") version "2.4.21" apply false
    id("org.jetbrains.kotlin.plugin.serialization") version "2.4.21" apply false
    id("org.jetbrains.compose") version "1.13.0" apply false
}

// ktfmt lays out every Kotlin file of both folders (D-GX; the width is in the .editorconfig at the repository's root).
val ktfmt = configurations.create("ktfmt") { isTransitive = false }

dependencies { ktfmt("com.facebook:ktfmt:0.64:with-dependencies") }

fun ktfmtTask(name: String, about: String, vararg options: String) =
    tasks.register<JavaExec>(name) {
        description = about
        classpath = ktfmt
        mainClass = "com.facebook.ktfmt.cli.Main"
        val sources =
            fileTree("..") {
                include("**/*.kt", "**/*.kts")
                exclude("**/build/**", "**/.gradle/**")
                exclude("**/Contract.kt", "**/UiContract.kt", "**/UiViews.kt") // written by clark.protocol.kotlin
            }
        val list = temporaryDir.resolve("args.txt") // the paths are too long together for a Windows command line
        doFirst {
            val flags = listOf("--kotlinlang-style", "--enable-editorconfig", "--quiet") + options
            list.writeText((flags + sources.files.map { it.path }.sorted()).joinToString("\n"))
        }
        args("@$list")
    }

ktfmtTask("formatKotlin", "Lays out the Kotlin files. If checkKotlin still names one, run it once more.")

ktfmtTask("checkKotlin", "Fails on a Kotlin file that formatKotlin would change.", "--dry-run", "--set-exit-if-changed")
