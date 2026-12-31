@echo off
rem Owner-run on each Windows computer Clark will control, sitting at it: runs the tests that need the real desktop,
rem then a guided walk-through of what the owner sees and feels when Clark takes the computer: the 3 s notice
rem toast, the red in-control border, the input hold (your mouse and keyboard are held for at most 10 s; the
rem Copilot key takes back), the picture-in-picture stash and a screenshot saved under data\runtime; the settle test
rem types into Notepad and expects the screen quiet again in well under 1 s (UI events arrive). One PASS or
rem FAIL line per step. The Claude desktop session cannot see or use the owner's screen, so this is run by hand.
chcp 65001 >nul
cd /d "%~dp0.."
set CLARK_SCREEN_TESTS=1
uv run pytest -m screen -q -p no:cacheprovider
set tests=%ERRORLEVEL%
set CLARK_SCREEN_TESTS=
uv run python -X utf8 -c "from clark.screen import capture; print('monitors (primary first, left top right bottom):', capture.monitors())"
uv run python -X utf8 -m clark.screen.check
set rc=%ERRORLEVEL%
if not %tests%==0 set rc=1
if %rc%==0 (
  echo PC control check passed on %COMPUTERNAME%.
) else (
  echo PC control check did NOT pass on %COMPUTERNAME%. Send the lines above to Claude.
)
pause
exit /b %rc%
