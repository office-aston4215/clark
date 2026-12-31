@echo off
cd /d "%~dp0.."
uv run python scripts/test_stack.py %*
