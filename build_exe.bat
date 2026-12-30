@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/3] Installing required packages...
python -m pip install --upgrade pyinstaller -r requirements.txt
if errorlevel 1 goto err
if not exist libmpv-2.dll echo WARNING: libmpv-2.dll is missing from this folder; ZenLive.exe will not start without it.

echo [2/3] Building ZenLive (onedir) package, this may take 1-2 minutes...
taskkill /F /IM "ZenLive.exe" >nul 2>&1
timeout /t 2 >nul
if exist "dist\ZenLive.exe" del /F /Q "dist\ZenLive.exe"
if exist "dist\ZenLive" rmdir /S /Q "dist\ZenLive"
if exist "dist\ZenLive\ZenLive.exe" (
    echo ERROR: Cannot remove dist\ZenLive. Check open windows or antivirus locks.
    goto err
)
python -m PyInstaller -y --clean ZenLive.spec
if errorlevel 1 goto err

python "%~dp0installer\release_checksums.py" --output "%~dp0dist\ZenLive\SHA256SUMS.txt" "%~dp0dist\ZenLive\ZenLive.exe"
if errorlevel 1 goto err

echo [3/3] Done.
echo.
echo EXE file : %~dp0dist\ZenLive\ZenLive.exe
echo SHA-256  : %~dp0dist\ZenLive\SHA256SUMS.txt
pause
exit /b 0
:err
echo.
echo An error occurred. Check the output above.
pause
exit /b 1
