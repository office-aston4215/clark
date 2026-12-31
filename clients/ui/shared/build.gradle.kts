// clients/ui/shared/build.gradle.kts
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
    id("org.jetbrains.kotlin.multiplatform")
    id("com.android.kotlin.multiplatform.library")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.compose")
    id("org.jetbrains.kotlin.plugin.serialization")
}

// The tunnel's hostname (`clark.apiHost`: gradle.properties, or -P) as the constant API_HOST of both apps.
val hosts =
    tasks.register("hosts") {
        val host = providers.gradleProperty("clark.apiHost")
        val dir = layout.buildDirectory.dir("generated/hosts")
        inputs.property("host", host)
        outputs.dir(dir)
        doLast {
            check(Regex("[a-z0-9-]+(\\.[a-z0-9-]+)+").matches(host.get())) {
                "clark.apiHost must be a hostname, not ${host.get()}"
            }
            dir.get()
                .file("Hosts.kt")
                .asFile
                .writeText("package com.aston4215.clark.ui\n\nconst val API_HOST = \"${host.get()}\"\n")
        }
    }

kotlin {
    jvm()
    androidLibrary {
        // Not com.aston4215.clark.ui: its generated R would collide with the radii object R (Theme.kt) in the classes
        // jar.
        namespace = "com.aston4215.clark.ui.shared"
        compileSdk { version = release(37) { minorApiLevel = 1 } } // Compose 1.13's AndroidX artifacts need 37.1
        minSdk = 34
        compilerOptions { jvmTarget.set(JvmTarget.JVM_17) }
        androidResources { enable = true } // the Compose resources (fonts, aurora.txt) as Android assets
    }
    sourceSets {
        commonMain.get().kotlin.srcDir(hosts)
        commonMain.dependencies {
            api("org.jetbrains.compose.runtime:runtime:1.13.0")
            api("org.jetbrains.compose.foundation:foundation:1.13.0")
            api("org.jetbrains.compose.material3:material3:1.9.0") // what compose.material3 resolves to with 1.13.0
            implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.13.0")
            implementation("org.jetbrains.kotlinx:kotlinx-coroutines-core:1.10.2")
            implementation("org.jetbrains.compose.components:components-resources:1.13.0")
            implementation("org.jetbrains.compose.ui:ui-backhandler:1.13.0") // the phone's back from a page
        }
        // Both targets run on a JVM: the socket and the clock are written once, with OkHttp (the app's own).
        val jvmShared by creating {
            dependsOn(commonMain.get())
            dependencies {
                implementation("com.squareup.okhttp3:okhttp:5.5.1")
                // Chat Markdown (BSD-2-Clause), see clients/NOTICE-UI.md
                implementation("org.commonmark:commonmark:0.32.0")
                implementation("org.commonmark:commonmark-ext-gfm-tables:0.32.0")
                implementation("org.commonmark:commonmark-ext-gfm-strikethrough:0.32.0")
            }
        }
        jvmMain.get().dependsOn(jvmShared)
        androidMain.get().dependsOn(jvmShared)
        // Chat formulas: GPL-2.0-or-later with the classpath exception, see clients/NOTICE-UI.md
        jvmMain.dependencies { implementation("org.scilab.forge:jlatexmath:1.0.7") }
        androidMain.dependencies { implementation("ru.noties:jlatexmath-android:0.2.0") }
        jvmTest.dependencies {
            implementation(kotlin("test"))
            implementation(
                "org.jetbrains.compose.ui:ui:1.13.0"
            ) // Path and Vertices need the Skia graphics (the aurora's meshes)
            implementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")
        }
    }
}

compose.resources {
    packageOfResClass = "com.aston4215.clark.ui.res"
    publicResClass = true // the desktop module draws the logo too
}

// ContractTest reads the samples the Python models export (contracts/ui), so the two sides cannot drift apart.
tasks.withType<Test>().configureEach {
    val samples = project.projectDir.resolve("../../../contracts/ui/samples")
    inputs.dir(samples.parentFile) // the samples and seal.json
    systemProperty("clark.uiSamples", samples.absolutePath)
    // DesignTokensTest reads the token file and the sources of both modules
    val ui = project.projectDir.resolve("..")
    inputs.files(ui.resolve("design/tokens.json"), ui.resolve("desktop/src/main"))
    systemProperty("clark.ui", ui.absolutePath)
}
