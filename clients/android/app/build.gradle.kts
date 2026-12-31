import java.net.URI
import java.security.MessageDigest
import java.util.Properties
import javax.inject.Inject

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.plugin.serialization")
    id("org.jetbrains.kotlin.plugin.compose")
}

// Values that are not committed: clients/android/local.properties, else -P<key>=... (a worktree's test run).
val local =
    Properties().apply {
        rootProject.file("local.properties").takeIf { it.exists() }?.reader()?.use { load(it) }
    }

fun given(key: String): String? =
    (local.getProperty(key) ?: findProperty(key) as String?)?.trim()?.takeIf { it.isNotEmpty() }

val keys =
    mapOf(
        "FIREBASE_API_KEY" to "clark.firebaseApiKey",
        "FIREBASE_APP_ID" to "clark.firebaseAppId",
        "FIREBASE_PROJECT_ID" to "clark.firebaseProjectId",
        "FIREBASE_SENDER_ID" to "clark.firebaseSenderId",
        "HOSTED_PUBLISHABLE_KEY" to "clark.hostedPublishableKey",
    )
val missingKeys = keys.values.filter { given(it) == null }

// Without them a debug build and the unit tests still run (that app can neither sign in nor be pushed to); a release
// stops before its first task.
gradle.taskGraph.whenReady {
    if (missingKeys.isNotEmpty() && allTasks.any { it.project == project && "Release" in it.name })
        throw GradleException(
            "A release needs a value for ${missingKeys.joinToString()}: add the lines <key>=... to " +
                "clients/android/local.properties"
        )
}

// Silero VAD goes into the app's assets; the repository commits no model files. The file setup fetched is used when
// this computer has it (in config.json's `data_dir`: an installed Clark, else the checkout's data folder), else the
// build fetches the one the Windows device pins. Its SHA-256 is checked either way.
val dataDir: File =
    System.getenv("LOCALAPPDATA")
        ?.let { File(it, "Clark\\config.json") }
        ?.takeIf { it.exists() }
        ?.let { (groovy.json.JsonSlurper().parse(it) as Map<*, *>)["data_dir"] as? String }
        ?.let(::File) ?: rootProject.file("../../data")
val vadModelFile = File(dataDir, "runtime/voice-models/silero_vad.onnx")

android {
    namespace = "com.aston4215.clark"
    compileSdk {
        version =
            release(37) {
                minorApiLevel =
                    1 // Compose 1.13's AndroidX artifacts need 37.1 (SDK Manager, SDK Platforms: Android 37.1)
            }
    }

    defaultConfig {
        applicationId = "com.aston4215.clark"
        minSdk = 34 // Android 14: the specialUse service type and the full-screen intent check
        targetSdk = 37
        // A release must count up to update the installed one: scripts\build_apk.py passes the commit count.
        versionCode = (findProperty("clark.versionCode") as String?)?.toInt() ?: 1
        versionName = "1.0.0"
        for ((field, key) in keys) {
            // "missing", not empty: Firebase refuses an empty value when the app starts
            buildConfigField("String", field, "\"${given(key) ?: "missing"}\"")
        }
    }

    // The release key stays on the build machine: the keystore in %LOCALAPPDATA%\Clark\android, its
    // password in keyring clark.core/android.release_key. scripts\build_apk.py passes both; without them the release
    // build is unsigned.
    val signingStore = System.getenv("CLARK_SIGNING_STORE")
    signingConfigs {
        create("release") {
            if (signingStore != null) {
                storeFile = file(signingStore)
                storeType = "pkcs12"
                storePassword = System.getenv("CLARK_SIGNING_PASSWORD")
                keyAlias = "clark"
                keyPassword = System.getenv("CLARK_SIGNING_PASSWORD")
            }
        }
    }

    buildTypes {
        release {
            if (signingStore != null) signingConfig = signingConfigs.getByName("release")
        }
    }

    // One app, two forms with one id and one key: the Data Layer between them needs both to be the same.
    // One ABI each: onnxruntime's others would add about 110 MB.
    flavorDimensions += "form"
    productFlavors {
        create("phone") {
            dimension = "form"
            isDefault = true
            ndk { abiFilters += "arm64-v8a" }
        } // the owner's phone
        create("wear") {
            dimension = "form"
            ndk { abiFilters += "armeabi-v7a" }
        } // Galaxy Watch8: 32-bit only
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions {
        unitTests.all {
            // ContractTest reads the samples the Python models export, so the two sides can never drift apart.
            val samples = rootProject.file("../../contracts/device/samples")
            it.inputs.dir(
                samples.parentFile
            ) // the samples and the vector files (*_cases.json) the Python tests read too
            it.systemProperty("clark.samples", samples.absolutePath)
            // VadTest: the Windows tests' fixture (the model: below)
            it.systemProperty(
                "clark.speech",
                rootProject.file("../windows/tests/device/fixtures/speech-ko-16k.pcm").absolutePath,
            )
        }
    }
}

abstract class VadModel : DefaultTask() {
    @get:InputFiles abstract val fetched: ConfigurableFileCollection // not InputFile: it may be missing
    @get:Input abstract val url: Property<String>
    @get:Input abstract val sha256: Property<String>
    @get:OutputDirectory abstract val outputDir: DirectoryProperty

    @TaskAction
    fun put() {
        val file = fetched.singleFile.takeIf { it.isFile }
        val bytes = file?.readBytes() ?: URI(url.get()).toURL().openStream().use { it.readBytes() }
        val found = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
        if (found != sha256.get())
            throw GradleException("${file ?: url.get()} is not the pinned VAD model: SHA-256 $found")
        outputDir.file("silero_vad.onnx").get().asFile.writeBytes(bytes)
    }
}

val vadModel =
    tasks.register<VadModel>("vadModel") {
        val pin = rootProject.file("../windows/src/clark/device/vad.py").readText()
        fun pinned(pattern: String) =
            Regex(pattern).find(pin)?.groupValues?.drop(1)?.joinToString("") ?: error("vad.py has no $pattern")
        fetched.from(vadModelFile)
        url = pinned("""VAD_URL = \(\s*"([^"]+)"\s*"([^"]+)"\s*\)""")
        sha256 = pinned("""VAD_SHA256 = "([0-9a-f]{64})"""")
    }

// The unit tests run the desktop onnxruntime (VadTest). Its Windows build needs the MSVC runtime 14.40 or newer, and
// DLL imports resolve from java.exe's folder first: Android Studio's JBR ships msvcp140 14.29 and the JVM crashes in
// it, so the tests run on JDK 27 (docs/environment.md); the app build keeps the JBR. The test classpath keeps only the
// desktop package of the same Java API.
tasks.withType<Test>().configureEach {
    javaLauncher = javaToolchains.launcherFor { languageVersion = JavaLanguageVersion.of(27) }
    jvmArgs("--enable-native-access=ALL-UNNAMED") // onnxruntime loads its natives with System.load
    inputs.files(vadModel) // VadTest reads the model
    doFirst {
        systemProperty("clark.vadModel", vadModel.get().outputDir.file("silero_vad.onnx").get().asFile.path)
    }
}

configurations
    .matching { it.name.endsWith("UnitTestRuntimeClasspath") }
    .configureEach {
        exclude(group = "com.microsoft.onnxruntime", module = "onnxruntime-android")
    }

/** Clark's license and the notices of what the app contains, as the assets `legal/...` (the repository's paths). */
abstract class Legal @Inject constructor(private val files: FileSystemOperations) : DefaultTask() {
    @get:Internal abstract val repo: DirectoryProperty
    @get:InputFiles @get:PathSensitive(PathSensitivity.RELATIVE) abstract val notices: ConfigurableFileCollection
    @get:OutputDirectory abstract val outputDir: DirectoryProperty

    @TaskAction
    fun put() {
        files.sync {
            from(repo) { include("LICENSE.md", "NOTICE.md", "licenses/**", "clients/NOTICE-UI.md") }
            into(outputDir.dir("legal"))
        }
    }
}

val legal =
    tasks.register<Legal>("legal") {
        val root = rootProject.layout.projectDirectory.dir("../..")
        repo = root
        notices.from(root.files("LICENSE.md", "NOTICE.md", "clients/NOTICE-UI.md"), root.dir("licenses").asFileTree)
    }

androidComponents {
    onVariants {
        it.sources.assets?.addGeneratedSourceDirectory(vadModel, VadModel::outputDir)
        it.sources.assets?.addGeneratedSourceDirectory(legal, Legal::outputDir)
    }
}

dependencies {
    implementation(platform("com.google.firebase:firebase-bom:35.2.0"))
    implementation("com.google.firebase:firebase-messaging")
    implementation("com.google.android.gms:play-services-location:21.4.0")
    implementation("com.google.android.gms:play-services-wearable:20.0.1")
    "phoneImplementation"("androidx.health.connect:connect-client:1.1.0")
    "wearImplementation"("androidx.health:health-services-client:1.1.0")
    "wearImplementation"("androidx.concurrent:concurrent-futures-ktx:1.3.0")
    "wearImplementation"("androidx.wear.compose:compose-material3:1.7.2")
    "wearImplementation"("androidx.wear.compose:compose-foundation:1.7.2")
    // Calls: a self-managed Telecom call, so a headset button, a car or a watch answers.
    implementation("androidx.core:core-telecom:1.1.0")
    implementation("com.squareup.okhttp3:okhttp:5.5.1")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.13.0")
    // CallService's scope; the version core-telecom and play-services already resolve to.
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.10.2")
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.32.0") // the onnxruntime the Python side locks
    // Azure Speech for Android (cloud only), the version uv.lock pins for the Windows device app.
    implementation("com.microsoft.cognitiveservices.speech:client-sdk:1.53.1")
    implementation(project(":ui-shared"))
    implementation("androidx.activity:activity-compose:1.12.0")
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.jetbrains.kotlinx:kotlinx-coroutines-test:1.10.2")
    // The same Java API with desktop natives, so VadTest runs the model on the JVM.
    testImplementation("com.microsoft.onnxruntime:onnxruntime:1.32.0")
}
