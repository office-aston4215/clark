@echo off
rem Owner-run: publishes the Cloudflare Worker "clark" (D-CG), which forwards aston4215.com/projects/clark/clark-mem* to the
rem Clark tunnel host. It replaces the Clark Prototype's Worker of the same name. Wrangler asks you to sign in to
rem Cloudflare in the browser the first time.
chcp 65001 >nul
cd /d "%~dp0..\worker\clark-mem"
echo Deploying the Worker "clark" from %CD% ...
call npx --yes wrangler@4.172.1 deploy
if errorlevel 1 (echo Deploy failed. & pause & exit /b 1)
echo Deploy finished.
pause
