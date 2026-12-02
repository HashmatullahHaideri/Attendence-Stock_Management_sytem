@echo off
rem ======================================================================
rem  Attendance Manager - one-click build
rem    1. creates .venv (first run) and installs requirements.txt
rem    2. generates icons if missing
rem    3. runs unit tests
rem    4. builds dist\AttendanceManager\ with PyInstaller
rem    5. builds installer_output\AttendanceManager_Setup_<ver>.exe with Inno Setup 6
rem  Optional: set PYTHON=path\to\python.exe before running to choose the interpreter.
rem ======================================================================
setlocal
cd /d "%~dp0"

if not defined PYTHON set "PYTHON=python"

if not exist ".venv\Scripts\python.exe" (
    echo [1/5] Creating virtual environment...
    "%PYTHON%" -m venv .venv
    if errorlevel 1 goto :error
)
set "VPY=%CD%\.venv\Scripts\python.exe"

echo [1/5] Installing requirements...
"%VPY%" -m pip install --disable-pip-version-check -q --upgrade pip
"%VPY%" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto :error

if not exist "app\resources\icon.ico" (
    echo [2/5] Generating icons...
    "%VPY%" tools\make_icons.py
    if errorlevel 1 goto :error
) else (
    echo [2/5] Icons present.
)

echo [3/5] Running tests...
"%VPY%" -m unittest discover -s tests -q
if errorlevel 1 goto :error

echo [4/5] Building executable with PyInstaller...
"%VPY%" -m PyInstaller --noconfirm --clean attendance_app.spec
if errorlevel 1 goto :error

"%VPY%" -c "from app.config import APP_VERSION; print(APP_VERSION)" > "%TEMP%\attendance_version.txt"
if errorlevel 1 goto :error
set /p APP_VERSION=<"%TEMP%\attendance_version.txt"
del "%TEMP%\attendance_version.txt" >nul 2>nul

echo [5/5] Building installer (version %APP_VERSION%)...
set "ISCC="
where iscc >nul 2>nul && set "ISCC=iscc"
if not defined ISCC if exist "%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%ProgramFiles%\Inno Setup 6\ISCC.exe" set "ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe"
if not defined ISCC if exist "%LocalAppData%\Programs\Inno Setup 6\ISCC.exe" set "ISCC=%LocalAppData%\Programs\Inno Setup 6\ISCC.exe"
if not defined ISCC (
    echo.
    echo Inno Setup 6 was not found - skipping the installer.
    echo Install it from https://jrsoftware.org/isdl.php and run build.bat again.
    echo The program itself is ready in: dist\AttendanceManager\AttendanceManager.exe
    goto :done
)
"%ISCC%" /Q /DMyAppVersion=%APP_VERSION% installer.iss
if errorlevel 1 goto :error

echo.
echo Done.
echo   Program:   dist\AttendanceManager\AttendanceManager.exe
echo   Installer: installer_output\AttendanceManager_Setup_%APP_VERSION%.exe
goto :done

:error
echo.
echo *** BUILD FAILED (see messages above) ***
endlocal
exit /b 1

:done
endlocal
exit /b 0
