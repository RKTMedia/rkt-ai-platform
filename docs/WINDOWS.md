# Windows setup / Установка в Windows

Download a Setup EXE and SHA256SUMS.txt from the [same release](https://github.com/RKTMedia/rkt-ai-platform/releases/latest). These are unsigned per-user online installers for Windows x64. Install Python 3.12 with pip and venv first. Check that python.exe is on PATH. Internet access is needed for dependencies.

Скачайте EXE и SHA256SUMS.txt из одного релиза. Установщики для Windows x64 не подписаны, работают от текущего пользователя и загружают зависимости через интернет. Установите Python 3.12 с pip и venv и добавьте python.exe в PATH.

```powershell
Get-FileHash .\RKT-AI-*-Setup.exe -Algorithm SHA256
Get-Content .\SHA256SUMS.txt
```

Compare the hashes before running. Type **yes** to install. / Сверьте хеши перед запуском. Для установки введите **yes**.

| Setup | Location under %LOCALAPPDATA% / Каталог | Start / Запуск |
|---|---|---|
| Client | RKT AI\Client | Start-Client.cmd |
| Server | RKT AI\Server | Start-Control.cmd |
| Agent | RKT AI\Agent | Start-RktAgent.cmd -Doctor |

Client creates Desktop, Start menu and Startup shortcuts. Server includes its own Agent; install the separate Agent only for standalone CLI use. In the relevant Agent folder copy config/local.example.json to config/local.json and choose your backend and installed model. No weights are bundled. These installers refuse to overwrite a non-empty folder. Keep existing data and configuration separate when upgrading.

Client создаёт ярлыки на рабочем столе, в меню «Пуск» и в автозагрузке. В Server уже есть Agent. Отдельный Agent нужен для самостоятельной работы через CLI. В каталоге нужного Agent скопируйте config/local.example.json в config/local.json, задайте адрес сервиса и имя установленной модели. Веса не включены. Установщик не перезаписывает непустые каталоги. При обновлении сохраните свои данные и конфигурацию отдельно.
