@echo off
REM ==============================================================
REM  FxSignalBot.exe banane wali file. Isay bot ke folder mein
REM  double-click karein. Python na ho to khud install karegi.
REM ==============================================================
setlocal
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
    echo Python nahi mila. Python 3.11 download ho raha hai, 1-2 minute lagenge...
    curl.exe -L -o "%TEMP%\python-setup.exe" https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe
    if errorlevel 1 goto fail
    "%TEMP%\python-setup.exe" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0 Include_tcltk=0
    if errorlevel 1 goto fail
    set "PATH=%LOCALAPPDATA%\Programs\Python\Python311;%LOCALAPPDATA%\Programs\Python\Python311\Scripts;%PATH%"
)

echo.
echo Zaroori packages install ho rahe hain...
python -m pip install --upgrade pip >nul
python -m pip install -r requirements.txt pyinstaller
if errorlevel 1 goto fail

echo.
echo EXE ban rahi hai (2-5 minute)...
python -m PyInstaller --noconfirm --clean --onefile --windowed --name FxSignalBot ^
  --add-data ".env.example;." --collect-data customtkinter ^
  --exclude-module tkinter --exclude-module unittest --exclude-module pydoc ^
  gui.py
if errorlevel 1 goto fail

if not exist "FxSignalBot" mkdir FxSignalBot
copy /y dist\FxSignalBot.exe FxSignalBot\ >nul
if not exist "FxSignalBot\.env" copy /y .env.example FxSignalBot\.env >nul
copy /y README_URDU.md FxSignalBot\ >nul
rmdir /s /q build >nul 2>nul
del /q FxSignalBot.spec >nul 2>nul

echo.
echo ==============================================================
echo  HO GAYA!  "FxSignalBot" folder mein FxSignalBot.exe tayyar hai.
echo  Usi folder mein .env file settings ke liye hai.
echo  Ab FxSignalBot.exe par double-click karein.
echo ==============================================================
start "" explorer "%~dp0FxSignalBot"
pause
exit /b 0

:fail
echo.
echo !!! Kuch masla aaya. Upar wala error ka screenshot bhej dein. !!!
pause
exit /b 1
