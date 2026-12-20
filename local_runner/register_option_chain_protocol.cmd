@echo off
rem One-time setup so option_chain.html can start the viewer service. Current user only, no admin rights needed.
rem   register_option_chain_protocol.cmd            adds the optionchain:// link
rem   register_option_chain_protocol.cmd /remove    takes it away again
set KEY=HKCU\Software\Classes\optionchain
if /i "%~1"=="/remove" (
    reg delete "%KEY%" /f
    exit /b %errorlevel%
)
reg add "%KEY%" /ve /d "URL:Option chain viewer" /f >nul
reg add "%KEY%" /v "URL Protocol" /d "" /f >nul
reg add "%KEY%\shell\open\command" /ve /d "\"%~dp0start_option_chain.cmd\" --no-browser" /f >nul
echo Registered optionchain:// for %~dp0start_option_chain.cmd
echo Open local_runner\option_chain.html; the browser asks once before it starts the service.
