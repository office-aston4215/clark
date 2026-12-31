@echo off
rem The Windows app from this checkout, against ui-api.
rem A computer that is not set up yet (no environment, or no session of this app) opens on the setup screens.
rem Needs clients\android\local.properties (the one Gradle build in clients\android configures the Android app too).
chcp 65001 >nul
cd /d "%~dp0.."
set "CLARK_ROOT=%CD%"
if not defined JAVA_HOME set "JAVA_HOME=C:\Program Files\Android\Android Studio\jbr"
if not defined ANDROID_HOME set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
cd clients\android
call .\gradlew.bat :ui-desktop:run
pause
