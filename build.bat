@echo off
REM ============================================================
REM  nai_batch_artist 一键打包脚本
REM  作用：打包前备份 dist 里的 config.json，打包后自动还原，
REM        避免每次重新打包都把你填好的配置清空。
REM  用法：双击本文件即可。
REM ============================================================
setlocal
cd /d "%~dp0"

set "DIST=dist\nai_batch_artist"
set "CFG=%DIST%\config.json"
set "BAK=%TEMP%\nai_batch_artist_config_backup.json"

echo [1/3] 备份现有配置...
if exist "%CFG%" (
    copy /Y "%CFG%" "%BAK%" >nul
    echo     已备份: %CFG%
) else (
    echo     dist 里暂无 config.json，跳过备份
    if exist "%BAK%" del /Q "%BAK%"
)

echo [2/3] 开始打包（会重建 dist 目录）...
python -m PyInstaller --noconfirm nai_batch_artist.spec
if errorlevel 1 (
    echo.
    echo [X] 打包失败！请检查上面的报错。
    echo     如果提示文件被占用，先关掉正在运行的 nai_batch_artist.exe 再重试。
    pause
    exit /b 1
)

echo [3/3] 还原配置...
if exist "%BAK%" (
    copy /Y "%BAK%" "%CFG%" >nul
    echo     已还原: %CFG%
) else (
    echo     无备份可还原（首次打包属正常，新生成的是空白配置）
)

echo.
echo [OK] 打包完成！产物在: %DIST%\nai_batch_artist.exe
echo      你在 dist 里填的配置已自动保留。
echo      如需分发/换目录使用，请复制整个 %DIST% 文件夹。
pause
endlocal
