# RKT AI Platform

[![Сборка и тесты Windows](https://github.com/RKTMedia/rkt-ai-platform/actions/workflows/windows.yml/badge.svg)](https://github.com/RKTMedia/rkt-ai-platform/actions/workflows/windows.yml)

**[Скачать установщики Windows](https://github.com/RKTMedia/rkt-ai-platform/releases/latest)** · [Установка](docs/WINDOWS.md) · [English](README.md)

[Релизы](https://github.com/RKTMedia/rkt-ai-platform/releases) · [История](CHANGELOG.md) · [Git](https://github.com/RKTMedia/rkt-ai-platform/commits/main/) · [Участие](CONTRIBUTING.md) · [Issues](https://github.com/RKTMedia/rkt-ai-platform/issues/new/choose)

## Как мы используем Codex

Разработчик использовал Codex на всех этапах создания платформы. При выпуске версии Codex анализирует изменения, запускает тесты, разбирает ошибки Windows-сборки и проверяет контрольные суммы. Пример: [исправление установки встроенного Agent](https://github.com/RKTMedia/rkt-ai-platform/commit/6e7f7cd94bc6aaf1fcb9ffc23b49177e28838020), при которой Server пытался копировать файлы поверх самих себя.

В режиме без графического интерфейса Codex может координировать задания через CLI и API Server, Agent выполняет их с подключённой LLM, а отдельная модель Supervisor при необходимости проверяет результат. [Интерфейсы, примеры и ограничения](docs/CODEX.md).

## Интерфейс

В Client и Server выберите **Language / Язык → English** или **Русский**, полностью закройте оба приложения и запустите их заново. По умолчанию в русскоязычной системе используется русский язык, в остальных английский. Переменная `RKT_UI_LANGUAGE=en` или `ru` задаёт язык процесса, в том числе справки Agent CLI. Чаты, ответы моделей и журналы не переводятся. Часть диагностических сообщений остаётся на русском.

[Client на английском](docs/client-en.png) · [Server](docs/server-en.png) · [Управление моделями](docs/models-en.png)

В Client рядом с чатом видна загрузка подключённого вычислителя. Server показывает расход видеопамяти, состояние компонентов и очередь заданий. Имена узлов и заголовки чатов скрыты.

![Стартовый экран Client](docs/client.png)

![Обзор Server: нагрузка и очередь заданий](docs/server.png)

<details><summary>Управление моделями до подключения вычислителя</summary>

![Модели](docs/models.png)

</details>

```mermaid
flowchart LR
    C[Client] -->|Задание| S[Server]
    S -->|Очередь| A[Agent]
    A <-->|Инференс| B[Модель]
    A -->|Прогресс и артефакты| S
    S -->|Результат| C
```

[Архитектура](docs/ARCHITECTURE.md) · [Релизы](https://github.com/RKTMedia/rkt-ai-platform/releases) · [История коммитов](https://github.com/RKTMedia/rkt-ai-platform/commits/main/)

Самостоятельно разворачиваемая AI-платформа для Windows: настольный клиент, независимые модельные endpoints, управление заданиями и дополнительные медиа-сценарии. Платформа рассчитана на сервисы, которыми вы управляете сами. В репозитории нет весов моделей и зависимости от закрытого сервиса RKT.

**Версии исходного выпуска:** Platform `3.6.24` · Client `3.6.66` · Server `3.6.57` · Agent `3.6.37`

## Возможности

- Настольный и headless-клиент, локальные рабочие пространства, чаты, вложения и сохраняемое состояние заданий.
- Серверный API и интерфейс оператора для модельных endpoints, очереди и состояния вычислителей.
- Устанавливаемый Agent с инструментами в заданной области доступа, локальным выполнением и дополнительными модельными/медиа-backend.
- OpenAI-совместимые endpoints и Ollama; интеграции с ComfyUI необязательны и требуют собственной установки и workflows.
- Настройки MCP, hooks, LSP и skills с привязкой к проекту.
- В репозитории нет весов моделей, пользовательских чатов, учётных данных и конфигурации реального окружения.

## Компоненты

| Путь | Назначение |
| --- | --- |
| `Client/` | Настольный интерфейс Windows и headless-клиент |
| `Server/` | Локальный API, интерфейс оператора и управление службой |
| `Server/Agent/` | Исполняемый runtime и инструменты на вычислителе |
| `Shared/` | Общие Qt-компоненты интерфейса |
| `docs/` | Публичная архитектура и инструкции |

## Требования

- Windows 10/11 для включённых установщиков и интерфейсов.
- Python 3.10 или новее со стандартным модулем `venv`.
- Модельный endpoint под вашим управлением, например Ollama или другой OpenAI-совместимый сервер.
- Дополнительно: ComfyUI и совместимые workflows для задач с изображениями и видео.

Весов моделей в репозитории нет. До запуска Agent укажите собственные endpoints, имена установленных моделей и локальные пути.

## Быстрый запуск

1. Клонируйте репозиторий и установите Python 3.10+.
2. Скопируйте `Server/Agent/config/local.example.json` в `Server/Agent/config/local.json`, задайте URL модели и имя установленной модели.
3. В PowerShell установите и запустите Server:

   ```powershell
   Set-Location .\Server
   .\Install.ps1 -NoLaunch -NoShortcut
   .\Start-Control.ps1
   ```

4. Установите и запустите Client:

   ```powershell
   Set-Location ..\Client
   .\Install.ps1 -NoLaunch
   .\Start-Client.cmd
   ```

5. Добавьте compute endpoint в настройках Client. API-ключи храните в переменных окружения или защищённом хранилище ОС, не в репозитории.

Подробности: [эксплуатация](docs/OPERATIONS.md), [Client](Client/README.md), [Server](Server/README.md), [Agent](Server/Agent/README.md).

## Дополнительная поддержка PDF и лицензии зависимостей

Извлечение текста и предпросмотр PDF необязательны. Для них установите `Client/requirements-pdf.txt` или `Server/requirements-pdf.txt`. PyMuPDF распространяется по AGPL-3.0 либо отдельной коммерческой лицензии Artifex; подробности в [уведомлениях о сторонних лицензиях](THIRD_PARTY_NOTICES.md). Лицензия MIT в этом репозитории относится к коду RKTMedia и не заменяет лицензии зависимостей.

## Безопасность

По умолчанию Server слушает только loopback. Не публикуйте его API напрямую в недоверенную сеть. Для удалённого доступа настройте доверенный TLS endpoint, аутентификацию и подходящие сетевые ограничения. Не добавляйте в Git `config/local.json`, учётные данные, локальные базы, веса моделей, логи и пользовательские рабочие пространства.

## Лицензия

Авторский код RKTMedia распространяется по MIT. Сторонние зависимости сохраняют собственные лицензии; см. [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Об авторе

На [RKTSocial](https://rktsocial.com/) публикую [технические статьи](https://rktsocial.com/blog) и [онлайн-инструменты](https://rktsocial.com/tools). Беру на заказ разработку, интеграции и доработку существующих проектов. По вопросам сотрудничества обращайтесь через сайт, а ошибки и предложения по платформе оставляйте в GitHub Issues.
