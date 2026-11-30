@echo off
REM Bot ko chalata hai, aur agar band ho jaye (internet gaya, error aaya) to 30 second baad dobara start karta hai.
cd /d "%~dp0"
:loop
echo [%date% %time%] Bot start ho raha hai...
python bot.py
echo [%date% %time%] Bot band hua. 30 second baad dobara start...
timeout /t 30 /nobreak >nul
goto loop
