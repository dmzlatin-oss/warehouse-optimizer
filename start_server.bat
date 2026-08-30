@echo off
chcp 65001 >nul
REM ============================================================
REM  Запуск dev-сервера Warehouse Optimizer (Django)
REM  Двойной клик по этому файлу поднимает сервер на :8006
REM  НЕ закрывайте окно, пока нужен сервер.
REM  Чтобы остановить: Ctrl+C в этом окне.
REM ============================================================

setlocal
REM Папка проекта (рядом с этим .bat)
set "PROJECT_DIR=%~dp0"

REM Сброс PYTHONPATH — иначе подхватится системный numpy (несовместим с venv)
set "PYTHONPATH="

REM Временные папки (чтобы Django/статика не ругались)
set "TMP=C:\tmp"
set "TEMP=C:\tmp"
if not exist "C:\tmp" mkdir "C:\tmp"

REM Переход в папку проекта
cd /d "%PROJECT_DIR%"

REM Запуск через venv (НЕ просто python — он WindowsApp-stub и падает)
echo Запуск сервера на http://127.0.0.1:8006 ...
"./venv/Scripts/python.exe" manage.py runserver 127.0.0.1:8006 --settings=config.settings.development

REM Если сервер упал — окно не закроется, увидите ошибку
echo.
echo Сервер остановлен. Нажмите любую клавишу для выхода.
pause >nul
endlocal
