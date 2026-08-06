# onec-dev-environment

Воспроизводимое развёртывание изолированной базы разработки из копии production.

Компонент разделяет универсальный процесс и локальные данные:

- сценарий развёртывания хранится в toolchain;
- путь к DT, целевая база и пользователи задаются локальным JSON-профилем;
- пароли хранятся только в DPAPI-защищённых `PSCredential` CLIXML-файлах;
- настройка пользователей и установка инструментов выполняются отдельными адаптерами;
- существующая целевая база никогда не перезаписывается автоматически.

## Режимы

Проверка и формирование плана без изменений:

```powershell
.\tools\onec_dev_environment\Deploy-OnecDevelopmentBase.ps1 `
    -ProfilePath .\config\onec-development-base.local.json `
    -PlanOnly
```

Развёртывание:

```powershell
.\tools\onec_dev_environment\Deploy-OnecDevelopmentBase.ps1 `
    -ProfilePath .\config\onec-development-base.local.json `
    -Execute `
    -Confirmation "DEPLOY:approval-development"
```

Адаптер получает путь к профилю и каталогу артефактов. Он обязан завершиться ненулевым кодом при любой ошибке. Этап `users` должен настроить тестовые учётные записи, этап `tools` — установить и проверить YAxUnit/MCP и другие проектные инструменты.

