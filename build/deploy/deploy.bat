@echo off
setlocal EnableExtensions
cd /d "%~dp0\..\.."
if not defined CCE_GIT_HASH (
  for /f "delims=" %%H in ('git rev-parse --short HEAD') do set "CCE_GIT_HASH=%%H"
)
if not defined CCE_GIT_HASH set "CCE_GIT_HASH=0000"
if not defined CCE_BUILD_TS for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyMMddHHmm"') do set "CCE_BUILD_TS=%%T"
echo [deploy] CCE_BUILD_TS=%CCE_BUILD_TS% CCE_GIT_HASH=%CCE_GIT_HASH%
set "WSLENV=CCE_GIT_HASH:CCE_BUILD_TS:CCE_SKIP_EXPORT:SKIP_IMAGE_ARCHIVE:EXPORT_ARCHIVE:DOCKER_PLATFORM:%WSLENV%"
for /f "usebackq delims=" %%I in (`wsl.exe -u root wslpath -a "%CD%"`) do set "WSL_DIR=%%I"
if not defined WSL_DIR exit /b 1
wsl.exe -u root -- bash -lc "cd '%WSL_DIR%' && bash ./build/deploy/deploy.sh"
exit /b %ERRORLEVEL%
