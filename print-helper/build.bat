@echo off
REM UltraAccounting Print Helper 1.4 - build 32-bit exe + installer on a Windows PC
REM Needs: 32-bit (x86) Python 3.12 as "py -3.12-32", Inno Setup 6.3+ (ISCC.exe)

setlocal
set VER=1.4.0
set PY=py -3.12-32
set ISCC="C:\Program Files (x86)\Inno Setup 6\ISCC.exe"

%PY% -c "import struct,sys; assert struct.calcsize('P')==4, 'need 32-bit Python'" || goto fail
%PY% -m pip install -r requirements-build.txt || goto fail

echo [1/4] Tests...
%PY% -m unittest test_helper test_layout test_v14 test_spool_mock || goto fail

echo [2/4] Icon...
%PY% make_icon.py icon.ico || goto fail

echo [3/4] PyInstaller (onefile, no console, x86)...
%PY% -m PyInstaller --noconfirm --onefile --noconsole --name UltraPrintHelper ^
  --icon "%CD%\icon.ico" --hidden-import pystray._win32 ^
  --distpath dist --workpath build --specpath build run_helper.py || goto fail

echo [4/4] Installer...
%ISCC% /DAppVer=%VER% installer.iss || goto fail

echo.
echo Done. Installer: dist\UltraPrintHelper-Setup.exe
goto end

:fail
echo BUILD FAILED
exit /b 1

:end
endlocal
