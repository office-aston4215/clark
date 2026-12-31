@echo off
rem Owner-run: builds the Windows setup into
rem Clark-Setup-<version>.exe at the top of the repository, or into the folder given as -Pclark.setupDir=<dir>.
rem It is the app image (Compose createDistributable: the app, its JVM, Clark's workspace tree and uv.exe) zipped and
rem wrapped by IExpress, which is part of Windows; running it shows Clark's own installer (Installer.kt).
rem uv.exe comes from PATH or `-Pclark.uv=<path>`; setup installs Python and the environment.
chcp 65001 >nul
cd /d "%~dp0..\clients\android"
if not defined JAVA_HOME set "JAVA_HOME=C:\Program Files\Android\Android Studio\jbr"
if not defined ANDROID_HOME set "ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk"
rem Android Studio's JBR has no jpackage: package with an installed JDK that has one (the newest found wins).
set "PACKAGE_JDK="
for /d %%J in ("%ProgramFiles%\Java\jdk-*" "%ProgramFiles%\Eclipse Adoptium\jdk-*" "%ProgramFiles%\Microsoft\jdk-*") do (
  if exist "%%~J\bin\jpackage.exe" set "PACKAGE_JDK=%%~J"
)
if not defined PACKAGE_JDK (echo No JDK with jpackage.exe found: install a JDK 17 or newer. & pause & exit /b 1)
echo Packaging with %PACKAGE_JDK%
call .\gradlew.bat :ui-desktop:packageSetup "-Pclark.packageJdk=%PACKAGE_JDK%" %*
if errorlevel 1 (echo Build failed. & pause & exit /b 1)
echo Built: Clark-Setup-^<version^>.exe, by default at the top of the repository
pause
