@echo off
rem Owner-run on the build machine: the signed release .apk, into
rem Clark-Phone-<version>.apk at the top of the repository. `--install` also installs it over adb, with
rem `--serial <serial>` when several devices are connected. `--watch` builds the watch's app (Clark-Watch-<version>.apk) instead.
rem Needs clients\android\local.properties and "Android 37.1" in Android Studio's
rem SDK Manager (SDK Platforms). The first run makes the release key (scripts\build_apk.py says where): back it up.
chcp 65001 >nul
cd /d "%~dp0.."
if not defined JAVA_HOME set "JAVA_HOME=C:\Program Files\Android\Android Studio\jbr"
if not defined ANDROID_HOME set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
uv run python scripts\build_apk.py %*
if errorlevel 1 (echo Failed: see above. & pause & exit /b 1)
echo %* | findstr /c:"--watch" >nul && (pause & exit /b 0)
echo.
echo On the phone, the first time: open Clark, "Sign in and allow permissions", then in the guide:
echo   1. "Allow restricted settings": the app info page opens; its menu (top right) has "Allow restricted settings".
echo   2. Sign in with the owner's email, password and authenticator code.
echo   3. Every other permission in the list, each showing "allowed" when you come back.
echo   4. Back in Clark: the Feed opens; the Devices page on the Main Computer lists the phone as connected.
pause
