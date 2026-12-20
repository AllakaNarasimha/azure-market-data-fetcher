@echo off
rem Starts the option chain viewer server (if it is not running yet) and opens it in the browser.
cd /d "%~dp0.."
start "Option chain viewer" /min ".venv\Scripts\python.exe" -m history_option_data.storage.chain_server %*
