@echo off
rem Deixa a TV da assistência (Preço Certo) abrindo sozinha, em tela cheia, quando o Windows liga.
rem Usa o Microsoft Edge que já vem no Windows 10/11, num perfil só da TV. Pode rodar de novo para
rem trocar o link. Para sair da tela cheia: Alt+F4.
chcp 65001 >nul
setlocal EnableExtensions DisableDelayedExpansion
title Instalar a TV da assistência

echo.
echo   TV da assistência do Preço Certo
echo   ================================
echo.
echo No Preço Certo, abra Operação ^> TV da assistência ^> Gerar link da TV ^> Copiar link.
echo.

:link
set "LINK="
set /p "LINK=Cole o link da TV e aperte Enter: "
if not defined LINK goto :link
echo(%LINK%| findstr /r /c:"^https://[^ ]*/tv#[A-Za-z0-9_-][A-Za-z0-9_-]*$" >nul
if errorlevel 1 (
  echo Esse não parece o link da TV ^(começa com https:// e tem /tv# no meio^). Tente de novo.
  goto :link
)

set "PERFIL=%LOCALAPPDATA%\TV-Assistencia"
set "INICIAR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\TV da assistencia.bat"
> "%INICIAR%" echo @echo off
>> "%INICIAR%" echo rem TV da assistência: espera a internet do Windows subir e abre o Edge em tela cheia.
>> "%INICIAR%" echo timeout /t 20 /nobreak ^>nul
>> "%INICIAR%" echo start "" msedge --kiosk "%LINK%" --edge-kiosk-type=fullscreen --no-first-run --user-data-dir="%PERFIL%"

echo.
echo Pronto. A TV abre sozinha em tela cheia quando o Windows liga.
echo Para a tela do monitor não apagar: Configurações ^> Sistema ^> Energia ^> Tela: Nunca.
echo Para sair da TV: Alt+F4.
start "" msedge --kiosk "%LINK%" --edge-kiosk-type=fullscreen --no-first-run --user-data-dir="%PERFIL%"
pause
exit /b 0
