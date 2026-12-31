@echo off
rem Owner-run, once, Local mode (docs/environment.md, "The migration squash"): marks the installed database as at the
rem squashed baseline. Refuses unless the history is 000900 to 000903. Takes a backup (python -m clark.backup), then in
rem one transaction replaces the history with the baseline's one row; prints it before and after. Then run setup again
rem (the Clark app): "migration up" finds nothing to apply. The first argument names another database container (a
rem rehearsal: no backup is taken).
chcp 65001 >nul
cd /d "%~dp0.."
echo Local mode. In Hosted mode close this: take a backup, then in the Supabase SQL editor run in one transaction
echo   begin; delete from supabase_migrations.schema_migrations;
echo   insert into supabase_migrations.schema_migrations (version, name, statements)
echo     values ('010000', 'v1_0_0', '{}'); commit;
echo and then setup again in the Clark app.
echo.
uv run python scripts\db_squash_mark.py %*
set rc=%ERRORLEVEL%
pause
exit /b %rc%
