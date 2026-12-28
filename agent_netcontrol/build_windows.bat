@echo off
rem Gera dist\agent_netcontrol.exe. Requer Python 3.10 ou mais recente no PATH.
setlocal
cd /d "%~dp0"
py -3 -m venv .venv || goto :erro
call .venv\Scripts\activate.bat || goto :erro
python -m pip install --upgrade pip || goto :erro
pip install -r requirements.txt "pyinstaller>=6.10,<7" || goto :erro
pyinstaller --noconfirm --clean --onefile --console --name agent_netcontrol --collect-all pysnmp --collect-submodules librouteros agent_netcontrol.py || goto :erro
copy /y config.example.env dist\config.example.env >nul
echo.
echo Pronto: dist\agent_netcontrol.exe
exit /b 0
:erro
echo Falha ao gerar o executavel. Veja a mensagem acima.
exit /b 1
