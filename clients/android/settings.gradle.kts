pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode = RepositoriesMode.FAIL_ON_PROJECT_REPOS
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "clark"

include(":app", ":ui-shared", ":ui-desktop")

// The UI both apps share. clients/ui has no settings file and no wrapper of its own.
project(":ui-shared").projectDir = file("../ui/shared")

project(":ui-desktop").projectDir = file("../ui/desktop")
