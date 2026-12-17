@echo off
rem Instala a ponte do Simpllis no computador da loja (Windows 10/11) e a deixa abrindo junto
rem com o Windows. Pode rodar de novo para atualizar ou trocar a chave.
chcp 65001 >nul
setlocal EnableExtensions
title Instalar a ponte do Simpllis
set "PYTHONIOENCODING=utf-8"
pushd "%~dp0.."

echo.
echo   Ponte do Simpllis para o Preço Certo
echo   ====================================
echo.

call :acha_python
if not defined PY (
  echo Instalando o Python 3.12. Pode aparecer um pedido de permissão do Windows...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  call :acha_python
)
if not defined PY (
  echo.
  echo Não consegui instalar o Python. Baixe em https://www.python.org/downloads/
  echo marque "Add python.exe to PATH" e rode este arquivo de novo.
  goto :falhou
)

echo Instalando a ponte...
"%PY%" -m pip install --disable-pip-version-check --upgrade pip >nul
"%PY%" -m pip install --disable-pip-version-check --upgrade ".[browser]"
if errorlevel 1 goto :falhou

:chave
echo.
echo No Preço Certo, abra Operação ^> Ponte do Simpllis ^> Gerar chave ^> Copiar chave.
"%PY%" -m cli_anything.simpllis ponte ligar
if errorlevel 1 (
  echo A chave não foi aceita. Tente de novo.
  goto :chave
)

set "INICIAR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\Ponte do Simpllis.bat"
echo @echo off> "%INICIAR%"
echo chcp 65001 ^>nul>> "%INICIAR%"
echo title Ponte do Simpllis>> "%INICIAR%"
echo set "PYTHONIOENCODING=utf-8">> "%INICIAR%"
echo :de_novo>> "%INICIAR%"
echo "%PY%" -m cli_anything.simpllis ponte rodar>> "%INICIAR%"
echo echo A ponte parou. Ela abre de novo em 30 segundos. Para parar de vez, feche esta janela.>> "%INICIAR%"
echo timeout /t 30 ^>nul>> "%INICIAR%"
echo goto de_novo>> "%INICIAR%"

echo.
echo Pronto. A ponte abre sozinha quando o Windows liga.
echo Ela vai abrir o Simpllis no navegador: entre, marque "Não sou um robô"
echo e escolha a empresa 2313 - APPLE CELL DOURADOS.
rem Fecha a ponte antiga (se estiver aberta) para ficar uma só: pelo processo que ela anotou e,
rem para a versão antiga que não anota, pelo título da janela.
"%PY%" -m cli_anything.simpllis ponte parar
taskkill /F /T /FI "WINDOWTITLE eq Ponte do Simpllis*" >nul 2>&1
start "Ponte do Simpllis" /min "%INICIAR%"
popd
pause
exit /b 0

:acha_python
set "PY="
for /f "delims=" %%P in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%P"
if defined PY exit /b 0
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
if defined PY exit /b 0
for /f "delims=" %%P in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PY=%%P"
if defined PY if not exist "%PY%" set "PY="
exit /b 0

:falhou
echo.
echo A instalação não terminou. Tire uma foto desta tela e mande para quem cuida do Preço Certo.
popd
pause
exit /b 1
