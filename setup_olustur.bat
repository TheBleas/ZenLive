@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

echo [1/4] Gecici derleme klasoru hazirlaniyor...
if exist "release_build" rmdir /S /Q "release_build"
mkdir "release_build\dist" 2>nul
mkdir "release_build\work" 2>nul
mkdir "release_build\streamlink" 2>nul

if not exist "libmpv-2.dll" (
    echo HATA: libmpv-2.dll proje kokunde bulunamadi.
    goto hata
)

echo [2/4] Temiz public-release ZenLive (onedir) derleniyor...
set "ZENLIVE_PUBLIC_RELEASE=1"
python -m PyInstaller -y --clean --distpath "%~dp0release_build\dist" --workpath "%~dp0release_build\work" "%~dp0ZenLive.spec"
set "ZENLIVE_PUBLIC_RELEASE="
if errorlevel 1 goto hata
if not exist "release_build\dist\ZenLive\ZenLive.exe" (
    echo HATA: release_build\dist\ZenLive\ZenLive.exe olusturulamadi.
    goto hata
)

echo [3/4] Tasinabilir Streamlink pakete ekleniyor...
set "SL_SRC="
if exist "C:\Program Files\Streamlink\bin\streamlink.exe" set "SL_SRC=C:\Program Files\Streamlink"
if "%SL_SRC%"=="" if exist "%LOCALAPPDATA%\Programs\Streamlink\bin\streamlink.exe" set "SL_SRC=%LOCALAPPDATA%\Programs\Streamlink"
if "%SL_SRC%"=="" (
    echo HATA: Sistemde Streamlink kurulumu bulunamadi. "winget install Streamlink.Streamlink" ile kurun.
    goto hata
)

robocopy "%SL_SRC%\bin" "release_build\streamlink\bin" /E /XD __pycache__ >nul
if errorlevel 8 goto hata
robocopy "%SL_SRC%\Python" "release_build\streamlink\Python" /E /XD __pycache__ >nul
if errorlevel 8 goto hata
robocopy "%SL_SRC%\pkgs" "release_build\streamlink\pkgs" /E /XD __pycache__ >nul
if errorlevel 8 goto hata
if exist "%SL_SRC%\LICENSE.txt" copy /Y "%SL_SRC%\LICENSE.txt" "release_build\streamlink\LICENSE.txt" >nul

"release_build\streamlink\bin\streamlink.exe" --version >nul 2>&1
if errorlevel 1 (
    echo HATA: Tasinabilir Streamlink dogrulanamadi.
    goto hata
)

echo [4/4] Kod imzalama (opsiyonel), Inno Setup ve SHA-256 olusturuluyor...
set "SIGN_TOOL="
for /f "delims=" %%I in ('where signtool 2^>nul') do if "%SIGN_TOOL%"=="" set "SIGN_TOOL=%%I"

set "ISCC_EXE="
if exist "%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe"
if "%ISCC_EXE%"=="" if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if "%ISCC_EXE%"=="" if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC_EXE=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if "%ISCC_EXE%"=="" (
    for /f "delims=" %%I in ('where iscc 2^>nul') do if "%ISCC_EXE%"=="" set "ISCC_EXE=%%I"
)
if "%ISCC_EXE%"=="" (
    echo HATA: Inno Setup 6 ISCC.exe bulunamadi.
    goto hata
)

if "%SIGN_TOOL%"=="" goto sign_skip
if not "%ZENLIVE_SIGN_PFX%"=="" goto sign_pfx
if not "%ZENLIVE_SIGN_THUMBPRINT%"=="" goto sign_thumb

:sign_skip
echo BILGI: Kod imzalama sertifikasi/signtool tanimli degil; imzasiz devam ediliyor.
"%ISCC_EXE%" "%~dp0installer\ZenLive.iss"
if errorlevel 1 goto hata
goto after_iscc

:sign_pfx
if "%ZENLIVE_SIGN_PASS%"=="" (
    "%SIGN_TOOL%" sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f "%ZENLIVE_SIGN_PFX%" "release_build\dist\ZenLive\ZenLive.exe" "release_build\streamlink\bin\streamlink.exe"
    if errorlevel 1 goto hata
    "%ISCC_EXE%" /DSignCommand=1 "/Szenlive_sign=%SIGN_TOOL% sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f $q%ZENLIVE_SIGN_PFX%$q $f" "%~dp0installer\ZenLive.iss"
) else (
    "%SIGN_TOOL%" sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f "%ZENLIVE_SIGN_PFX%" /p "%ZENLIVE_SIGN_PASS%" "release_build\dist\ZenLive\ZenLive.exe" "release_build\streamlink\bin\streamlink.exe"
    if errorlevel 1 goto hata
    "%ISCC_EXE%" /DSignCommand=1 "/Szenlive_sign=%SIGN_TOOL% sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /f $q%ZENLIVE_SIGN_PFX%$q /p $q%ZENLIVE_SIGN_PASS%$q $f" "%~dp0installer\ZenLive.iss"
)
if errorlevel 1 goto hata
goto after_iscc

:sign_thumb
"%SIGN_TOOL%" sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /sha1 "%ZENLIVE_SIGN_THUMBPRINT%" "release_build\dist\ZenLive\ZenLive.exe" "release_build\streamlink\bin\streamlink.exe"
if errorlevel 1 goto hata
"%ISCC_EXE%" /DSignCommand=1 "/Szenlive_sign=%SIGN_TOOL% sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 /sha1 %ZENLIVE_SIGN_THUMBPRINT% $f" "%~dp0installer\ZenLive.iss"
if errorlevel 1 goto hata

:after_iscc

python "%~dp0installer\release_checksums.py" --output "%~dp0release\SHA256SUMS.txt" "%~dp0release\ZenLive_Setup.exe"
if errorlevel 1 goto hata

echo Gecici derleme dosyalari temizleniyor...
if exist "release_build" rmdir /S /Q "release_build"

echo.
echo TAMAMLANDI: %~dp0release\ZenLive_Setup.exe
echo SHA-256  : %~dp0release\SHA256SUMS.txt
exit /b 0

:hata
echo.
echo HATA: Setup olusturma basarisiz oldu.
exit /b 1
