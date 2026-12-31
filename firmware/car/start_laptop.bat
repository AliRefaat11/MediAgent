@echo off
rem Double-click this on the laptop. It opens the message centre (Mosquitto) for the car and starts the remote.
rem Windows asks for permission: it stops the Mosquitto service, which only answers this laptop itself,
rem and lets devices on a private Wi-Fi reach port 1883.
net session >nul 2>&1
if errorlevel 1 (powershell -NoProfile -Command "Start-Process -FilePath '%~f0' -Verb RunAs" & exit /b)
cd /d "%~dp0"
set MQ=C:\Program Files\Mosquitto\mosquitto.exe
if not exist "%MQ%" (echo Mosquitto is missing. Install it from mosquitto.org/download, then run this again. & pause & exit /b)
set PY=%LOCALAPPDATA%\Programs\Python\Python311\python.exe
if not exist "%PY%" set PY=python
net stop mosquitto >nul 2>&1
netsh advfirewall firewall delete rule name="MediAgent car" >nul 2>&1
netsh advfirewall firewall add rule name="MediAgent car" dir=in action=allow protocol=TCP localport=1883 profile=private >nul
(echo listener 1883
echo allow_anonymous true)>"%TEMP%\mediagent_mosquitto.conf"
start "Message centre - keep this window open" "%MQ%" -c "%TEMP%\mediagent_mosquitto.conf" -v
"%PY%" -m pip install --quiet --disable-pip-version-check paho-mqtt
echo.
echo ==== Write this address in secrets.h (MQTT_HOST) ====
powershell -NoProfile -Command "Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway } | ForEach-Object { $_.IPv4Address.IPAddress }"
echo ==== This must say Private. If it says Public: Settings, Network, Wi-Fi, your network, Private ====
powershell -NoProfile -Command "Get-NetConnectionProfile | ForEach-Object { $_.Name + ': ' + $_.NetworkCategory }"
echo.
"%PY%" car_remote.py
pause
