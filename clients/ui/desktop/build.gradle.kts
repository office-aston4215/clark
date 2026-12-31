// clients/ui/desktop/build.gradle.kts
import java.util.Properties
import org.jetbrains.compose.desktop.application.tasks.AbstractCreateDistributableTask

plugins {
    id("org.jetbrains.kotlin.jvm")
    id("org.jetbrains.kotlin.plugin.compose")
    id("org.jetbrains.compose")
}

dependencies {
    implementation(project(":ui-shared"))
    // What compose.desktop.currentOs named; the artifact holds every desktop OS's binaries, packaging keeps one.
    implementation("org.jetbrains.compose.ui:ui:1.13.0")
    implementation("org.jetbrains.compose.foundation:foundation:1.13.0")
    implementation("org.jetbrains.kotlinx:kotlinx-serialization-json:1.13.0")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-swing:1.10.2")
    implementation(
        "androidx.lifecycle:lifecycle-runtime-compose:2.11.0"
    ) // what Compose resolves to at run time (rememberLifecycleOwner)
    implementation("net.java.dev.jna:jna-platform:5.19.1") // the window procedure (WindowFrame.kt)
    // The Browser page's WebView2 (BrowserTabs.kt), see clients/NOTICE-UI.md. Its POM names a platform-less parent
    // that only Eclipse's own build resolves.
    implementation("org.eclipse.platform:org.eclipse.swt.win32.win32.x86_64:3.136.0") { isTransitive = false }
    testImplementation(kotlin("test"))
}

// The `.exe`: the app and its JVM, Clark's workspace tree as it is in the repository
// (REPO_ROOT keeps its shape: `<resources>/clark`) and uv.exe (`-Pclark.uv=<path>`, else `uv` on PATH), which
// installs Python and the locked environment at setup.
val repo = rootDir.resolve("../..").canonicalFile
val clarkResources = layout.buildDirectory.dir("clark-resources")
val bundleClark by
    tasks.registering(Sync::class) {
        into(clarkResources.map { it.dir("windows") })
        from(repo) {
            include(
                "pyproject.toml",
                "uv.lock",
                "shared/**",
                "core/**",
                "clients/windows/**",
                "supabase/**",
                "LICENSE.md",
                "NOTICE.md",
                "licenses/**",
                "clients/NOTICE-UI.md",
                "clients/ui/desktop/icons/clark.ico",
            ) // the toasts' icon (clark.device.toast ICON), at its checkout path
            exclude(
                "**/__pycache__/**",
                "**/.venv/**",
                "**/tests/**",
                "**/.pytest_cache/**",
                "supabase/.temp/**",
                "supabase/.branches/**",
            )
            into("clark")
        }
        from(
            providers
                .gradleProperty("clark.uv")
                .map { file(it) }
                .orElse(
                    provider {
                        val found =
                            System.getenv("PATH")
                                .split(File.pathSeparator)
                                .map { File(it, "uv.exe") }
                                .firstOrNull { it.isFile }
                        found ?: error("uv.exe is not on PATH: pass -Pclark.uv=<path to uv.exe>")
                    }
                )
        )
    }

val appVersion = "1.0.0"
// Clark's publisher: the Installed apps entry (Installer.kt PUBLISHER), the version info of both `.exe`s
// and
// the subject of their code-signing certificate, which is the Android release key's (scripts/build_apk.py DNAME).
val publisher = "Aston4215"
val signer = "CN=Clark, O=Aston4215, C=KR"
val brand = file("brand.ps1")

fun brandArgs(exe: File, vararg more: String) =
    listOf(
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        brand.path,
        "-Exe",
        exe.path,
        *more,
    )

compose.desktop {
    application {
        mainClass = "com.aston4215.clark.ui.desktop.MainKt"
        providers.gradleProperty("clark.packageJdk").orNull?.let {
            javaHome = it
        } // a JDK with jpackage (build-exe.cmd)
        nativeDistributions {
            // Only the app image (createDistributable): packageSetup wraps it, no MSI (the boards draw Clark's own
            // installer).
            packageName = "Clark"
            packageVersion = appVersion
            vendor = publisher
            description = "Clark"
            modules("jdk.httpserver") // the reports (ReportServer.kt)
            copyright =
                "Copyright 2027 $publisher" // ASCII, as the setup's: IExpress reads its SED in the ANSI code page
            windows {
                iconFile.set(file("icons/clark.ico"))
            } // the owner's Logo_Clark.png (D:\\assets\\logos), 16-256 px
            providers.gradleProperty("clark.packageDir").orNull?.let {
                outputBaseDir.set(file(it))
            } // when old files are held open
            appResourcesRootDir.set(clarkResources)
        }
    }
}

tasks.matching { it.name == "prepareAppResources" }.configureEach { dependsOn(bundleClark) }

// The sign-in project every Clark shares, baked in so setup never asks for it (Baked.kt), from the build machine's
// clients/android/local.properties: its URL `clark.authUrl` and publishable key `clark.hostedPublishableKey` (the
// Android app's). Public values only: each owner's secrets (the tunnel token, the
// Google client) stay setup answers kept in their own keyring, never in the distributed app.
val localProps =
    Properties().apply { rootProject.file("local.properties").takeIf { it.isFile }?.reader()?.use { load(it) } }
val bakedDir = layout.buildDirectory.dir("baked")
val baked by
    tasks.registering(WriteProperties::class) {
        destinationFile.set(bakedDir.map { it.file("clark-baked.properties") })
        property("auth_url", localProps.getProperty("clark.authUrl")?.trim().orEmpty())
        property("publishable_key", localProps.getProperty("clark.hostedPublishableKey")?.trim().orEmpty())
    }

sourceSets.main { resources.srcDir(bakedDir) }

tasks.processResources { dependsOn(baked) }

// The setup (boards ReinstallWin, UninstallWin): the app image zipped, then wrapped with install.cmd in one
// self-extracting Clark-Setup-<version>.exe by IExpress (built into Windows). install.cmd unpacks the zip with Windows'
// tar.exe into a temporary folder and runs its `Clark.exe --install` (Installer.kt), with no console window; the
// temporary folder goes when the installer exits. Out in `-Pclark.setupDir=<dir>`, else the top of the
// repository.
val setupStage = layout.buildDirectory.dir("setup-stage")

// Compose registers createDistributable after this script: looked up when these are configured.
fun image() = tasks.named<AbstractCreateDistributableTask>("createDistributable")

val signApp =
    tasks.register<Exec>("signApp") { // the launcher Clark.exe, before it is zipped
        dependsOn(image())
        doFirst {
            commandLine(
                brandArgs(
                    image().get().destinationDir.get().asFile.resolve("Clark/Clark.exe"),
                    "-Sign",
                    "-Subject",
                    signer,
                )
            )
        }
    }
val zipApp by
    tasks.registering(Zip::class) {
        val image = image()
        dependsOn(signApp)
        from(image.flatMap { it.destinationDir }) // holds Clark\
        archiveFileName.set("Clark.zip")
        destinationDirectory.set(setupStage)
        isZip64 = true
    }

val installCmd =
    """
    @echo off
    rem Run by IExpress from its extraction folder (Clark-Setup-<version>.exe); arguments pass on (/C:"cmd /c install.cmd --root <dir>").
    set "T=%TEMP%\Clark-Setup-%RANDOM%%RANDOM%"
    mkdir "%T%" || exit /b 1
    "%SystemRoot%\System32\tar.exe" -xf "%~dp0Clark.zip" -C "%T%" || (rmdir /s /q "%T%" & exit /b 1)
    start "" /wait "%T%\Clark\Clark.exe" --install %*
    rmdir /s /q "%T%"
    """
        .trimIndent()
        .replace("\n", "\r\n") + "\r\n"

/** IExpress's SED: no prompt, no licence, no extraction animation, the command's window hidden, no reboot. */
fun sed(target: File, stage: File) =
    """
    [Version]
    Class=IEXPRESS
    SEDVersion=3
    [Options]
    PackagePurpose=InstallApp
    ShowInstallProgramWindow=1
    HideExtractAnimation=1
    UseLongFileName=1
    InsideCompressed=0
    CAB_FixedSize=0
    CAB_ResvCodeSigning=0
    RebootMode=N
    InstallPrompt=%InstallPrompt%
    DisplayLicense=%DisplayLicense%
    FinishMessage=%FinishMessage%
    TargetName=%TargetName%
    FriendlyName=%FriendlyName%
    AppLaunched=%AppLaunched%
    PostInstallCmd=%PostInstallCmd%
    VersionInfo=VersionSection
    AdminQuietInstCmd=%AdminQuietInstCmd%
    UserQuietInstCmd=%UserQuietInstCmd%
    SourceFiles=SourceFiles
    [Strings]
    InstallPrompt=
    DisplayLicense=
    FinishMessage=
    TargetName=${target.path}
    FriendlyName=Clark Setup
    AppLaunched=cmd /c install.cmd
    PostInstallCmd=<None>
    AdminQuietInstCmd=
    UserQuietInstCmd=
    FILE0="install.cmd"
    FILE1="Clark.zip"
    [VersionSection]
    CompanyName=$publisher
    FileDescription=Clark Setup
    FileVersion=$appVersion
    ProductName=Clark
    ProductVersion=$appVersion
    LegalCopyright=Copyright 2027 $publisher
    OriginalFilename=${target.name}
    InternalName=Clark Setup
    [SourceFiles]
    SourceFiles0=${stage.path}\
    [SourceFiles0]
    %FILE0%=
    %FILE1%=
"""
        .trimIndent()
        .replace("\n", "\r\n") + "\r\n"

val setupDir = providers.gradleProperty("clark.setupDir").map { file(it) }.orElse(repo)
val setupTarget = setupDir.map { it.resolve("Clark-Setup-$appVersion.exe") }
val iexpress =
    tasks.register<Exec>("iexpress") {
        inputs.files(zipApp)
        val stage = setupStage.get().asFile
        val target = setupTarget.get()
        outputs.file(target)
        doFirst {
            target.parentFile.mkdirs()
            target.delete()
            stage.resolve("install.cmd").writeText(installCmd)
            stage.resolve("setup.sed").writeText(sed(target, stage))
        }
        commandLine(
            "${System.getenv("SystemRoot")}\\System32\\iexpress.exe",
            "/N",
            "/Q",
            stage.resolve("setup.sed").path,
        )
        doLast { check(target.isFile) { "IExpress made no $target" } }
    }

// IExpress gives its setup wextract's icon: Clark's goes in, then the setup is signed (brand.ps1).
tasks.register<Exec>("packageSetup") {
    dependsOn(iexpress)
    commandLine(brandArgs(setupTarget.get(), "-Icon", file("icons/clark.ico").path, "-Sign", "-Subject", signer))
}
