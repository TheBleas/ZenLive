@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo [1/3] Gerekli paketler kuruluyor...
python -m pip install --upgrade pyinstaller -r requirements.txt
if errorlevel 1 goto hata
if not exist libmpv-2.dll echo UYARI: libmpv-2.dll bu klasorde yok, exe calismaz.

echo [2/3] ZenLive (onedir) paketi olusturuluyor, 1-2 dakika surebilir...
taskkill /F /IM "ZenLive.exe" >nul 2>&1
timeout /t 2 >nul
if exist "dist\ZenLive.exe" del /F /Q "dist\ZenLive.exe"
if exist "dist\ZenLive" rmdir /S /Q "dist\ZenLive"
if exist "dist\ZenLive\ZenLive.exe" (
    echo HATA: dist\ZenLive silinemiyor. Acik pencere/antivirus kilidini kontrol et.
    goto hata
)
python -m PyInstaller -y --clean ZenLive.spec
if errorlevel 1 goto hata

python "%~dp0installer\release_checksums.py" --output "%~dp0dist\ZenLive\SHA256SUMS.txt" "%~dp0dist\ZenLive\ZenLive.exe"
if errorlevel 1 goto hata

echo [3/3] Tamamlandi.
echo.
echo EXE dosyasi: %~dp0dist\ZenLive\ZenLive.exe
echo SHA-256    : %~dp0dist\ZenLive\SHA256SUMS.txt
pause
exit /b 0
:hata
echo.
echo Bir hata olustu. Yukaridaki yaziyi kontrol et.
pause
exit /b 1
