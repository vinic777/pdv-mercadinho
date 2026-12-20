@echo off
chcp 65001 >NUL
title PDV Mercadinho
mode con: cols=100 lines=32
cd /d "%~dp0"
set "PY="
for %%V in (3.14 3.13 3.12) do (
  if not defined PY (
    py -V:%%V --version >NUL 2>NUL && set "PY=py -V:%%V"
  )
)
if not defined PY (
  echo.
  echo Nao encontrei o Python 3.14 - o 3.15 ainda nao e compativel.
  echo Instalando o Python 3.14...
  py install 3.14
  py -V:3.14 --version >NUL 2>NUL && set "PY=py -V:3.14"
)
if not defined PY (
  echo.
  echo Nao foi possivel preparar o Python.
  echo Abra o cmd e rode:  py install 3.14
  pause
  exit /b
)
echo Usando: %PY%
%PY% -c "import curses" 2>NUL
if errorlevel 1 (
  echo Instalando componente de tela [windows-curses]...
  %PY% -m pip install windows-curses
)
%PY% pdv.py
if errorlevel 1 pause
