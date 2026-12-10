@echo off
rem Builds a stand-alone folder version of In2Table in dist\In2Table\
rem (In2Table.exe plus its support files; no Python needed to run it),
rem and dist\In2Table-windows.zip to attach to a GitHub release.
cd /d "%~dp0"
where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")
rem truststore + certifi let the Update button verify GitHub's certificate reliably
%PY% -m pip install --upgrade pyinstaller pillow truststore certifi || goto :error
%PY% tools\make_icon.py || goto :error
%PY% -m PyInstaller --noconfirm --clean --windowed --onedir --name In2Table ^
    --icon assets\In2Table.ico --add-data "assets;assets" In2Table.pyw || goto :error
if exist build rmdir /s /q build
if exist dist\In2Table-windows.zip del dist\In2Table-windows.zip
powershell -NoProfile -Command "Compress-Archive -Path 'dist\In2Table' -DestinationPath 'dist\In2Table-windows.zip'" || goto :error
echo.
echo Done. Start dist\In2Table\In2Table.exe
echo To publish: attach dist\In2Table-windows.zip to a new GitHub release (see README).
goto :eof
:error
echo Build failed.
exit /b 1
