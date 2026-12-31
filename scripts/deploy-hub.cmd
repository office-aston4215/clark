@echo off
rem Owner-run: publishes the Cloudflare Worker "clark-hub" (D-HQ) at clark.aston4215.com. "deploy-hub.cmd secrets"
rem asks for its secret values first; needed once. Wrangler asks you to sign in to Cloudflare the first time.
chcp 65001 >nul
setlocal
set WRANGLER=npx --yes wrangler@4.172.1
cd /d "%~dp0..\worker\clark-hub"
set /p OWNER_ID=Your user id in the sign-in project: 
node -e "process.exit(/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(process.env.OWNER_ID || '') ? 0 : 1)"
if errorlevel 1 (echo That is not a user id, like 01234567-89ab-cdef-0123-456789abcdef in lower case. & pause & exit /b 1)
if not "%~1"=="secrets" goto deploy
rem The id shown below is the one stored: it is typed once.
<nul set /p "=%OWNER_ID%" | call %WRANGLER% secret put OWNER_ID
if errorlevel 1 (echo OWNER_ID was not stored. & pause & exit /b 1)
for %%s in (CF_TOKEN CF_ACCOUNT CF_ZONE OWNER_TUNNEL PUSH_SECRET) do (
  call %WRANGLER% secret put %%s
  if errorlevel 1 (echo %%s was not stored. & pause & exit /b 1)
)
set /p FCM_FILE=Path of the Firebase service account's JSON key file: 
call %WRANGLER% secret put FCM_ACCOUNT < "%FCM_FILE%"
if errorlevel 1 (echo FCM_ACCOUNT was not stored. & pause & exit /b 1)
:deploy
set SHOW=import('./address.js').then(async m =^> console.log(m.originOf(await m.idOf(process.env.OWNER_ID), {BASE_DOMAIN: 'aston4215.com'})))
echo Your tunnel must answer at this hostname, with the four paths of docs\environment.md:
node -e "%SHOW%"
if errorlevel 1 (pause & exit /b 1)
choice /m "Is the hostname on your tunnel"
if errorlevel 2 (echo Nothing was deployed. & pause & exit /b 1)
echo Deploying the Worker "clark-hub" from %CD% ...
call %WRANGLER% deploy
if errorlevel 1 (echo Deploy failed. & pause & exit /b 1)
echo Deploy finished.
pause
