# Пилот семантического Scenario Engine

## Цель

Проверить, что Codex может передать детерминированному runner компактный ScenarioSpec, получить машинно проверяемый результат и не управлять веб-клиентом интерактивно. Критерии: один реальный сценарий, отсутствие ручных действий, evidence после запуска и отсутствие оставшихся тестовых сеансов.

## Реализация

Создан компонент `onec-scenario`:

- JSON-контракт версии 1;
- акторы, роли и последовательные события `emit`/`waitFor`;
- семантические действия и локальный element registry;
- Playwright runner с отдельным BrowserContext;
- trace только после ввода учётных данных;
- screenshot, URL и видимый текст при ошибке;
- correlation ID и длительности шагов;
- fail-closed тип среды: только `test` или `development-copy`;
- учётные данные только через переменные окружения;
- снимок серверных сеансов до запуска и точечная очистка новых WebClient-сеансов тестовых пользователей через `rac`;
- выгрузка журнала регистрации серверной базы через `ibcmd` за точный интервал сценария;
- классификация Warning, Error и событий аутентификации;
- контракты изолированного `ibsrv` и временного database-filtered `logcfg.xml` с восстановлением исходного файла.

## Наблюдения

Первая попытка на старой файловой IIS-публикации корректно завершилась как `product_failure`. Evidence показал сообщение о невозможности входа, а журнал регистрации — активность фоновых заданий. Нажатие повторного запуска не выполнялось; публикация исключена из пилота как неизолированная.

Для чистого запуска выбрана уже опубликованная серверная копия `UT2507`. До сценария через временный `ras` подтверждено отсутствие активных сеансов. Сценарий выполнил:

1. открытие веб-клиента;
2. вход тестового актора;
3. ожидание семантического элемента готовности приложения;
4. закрытие браузера;
5. завершение созданного пассивного WebClient-сеанса через `rac`;
6. независимую проверку отсутствия оставшихся сеансов.

## Результат

Итоговый запуск получил `pass`:

- общая длительность: 10 627 мс;
- открытие страницы: 63 мс;
- вход: 1 001 мс;
- готовность приложения: 6 984 мс;
- завершено тестовых сеансов: 1;
- сохранённых неидентифицированных сеансов: 0;
- сеансов после независимой проверки: 0.

Артефакты пилота локальны и исключены из Git. В репозитории находятся только общие контракты, runner, пример без секретов и автономные тесты.

## Вывод

Критерий первого этапа достигнут: один реальный пользовательский сценарий выполняется headless без ручного вмешательства и возвращает компактный результат. Подход сокращает браузерные действия Codex и объём UI-контекста без ослабления YAxUnit и статических gates.

Release gate первого этапа закрыт реальным серверным пилотом. Следующий этап — fixture manager и устойчивые действия 1С.

## Повторная проверка журналов

После добавления журналов smoke-сценарий повторно выполнен на `UT2507` с постоянной тестовой учётной записью из DPAPI-хранилища:

- результат: `pass`;
- длительность: 9 501 мс;
- событий журнала регистрации: 25;
- Warning: 0;
- Error: 0;
- блокирующих событий: 0;
- завершено новых WebClient-сеансов: 1;
- оставшихся сеансов: 0.

Пилот также выявил, что WebClient до успешной аутентификации регистрирует анонимные `AuthenticationError` уровня Information. Классификатор считает их блокирующими только при отсутствии последующего события успешной аутентификации в той же паре connection/session.

## Серверный пилот технологического журнала

Повышенный runner временно установил database-filtered `logcfg.xml` для `UT2507`, дождался подхвата конфигурации сервером, выполнил сценарий и восстановил исходное отсутствие файла. Итог:

- сценарий: `pass`, 9 691 мс;
- журнал регистрации: 22 события, Error 0, блокирующих событий 0;
- технологический журнал: 11 файлов, 237 событий;
- `QERR`: 0;
- `EXCP`: 6 ожидаемых Warning, все совпали с явно заданным локальным baseline;
- непредусмотренных блокирующих событий: 0;
- завершён единственный созданный WebClient-сеанс;
- сеансов `UT2507` после независимой проверки: 0;
- временный `logcfg.xml` удалён, процессов runner не осталось.

Пилот показал две особенности реальной платформы: предварительная WebClient-аутентификация создаёт ожидаемые Warning `EXCP`, а криптографический fallback может создавать Warning файловой операции. Они не исключены глобально: конкретные подстроки перечисляются в локальном `ignoredEventPatterns`, продолжают учитываться в evidence и не скрывают остальные `ERROR`, `QERR` или `EXCP`. Для файловых копий остаётся полностью изолированный режим собственного `ibsrv`.

## Источники

- Playwright BrowserContext: https://playwright.dev/python/docs/api/class-browsercontext
- Playwright locators: https://playwright.dev/python/docs/locators
- Playwright Trace Viewer: https://playwright.dev/python/docs/trace-viewer-intro
- Vanessa Automation: https://github.com/Pr-Mex/vanessa-automation
- 1C file-mode scheduled jobs and `allowexecutescheduledjobs`: https://kb.1ci.com/1C_Enterprise_Platform/Guides/Developer_Guides/1C_Enterprise_8.3.22_Developer_Guide/Chapter_19._Job_feature/19.4._Executing_background_jobs_in_different_environments/19.4.1._File_mode/
- 1C standalone server `--schedule-jobs=deny`: https://kb.1ci.com/1C_Enterprise_Platform/Guides/Administrator_Guides/1C_Enterprise_8.3.27_Administrator_Guide/Appendix_4._Startup_command_lines_of_system_components_and_description_of_additional_utilities/4.10._Standalone_server_administration_utility__ibcmd_/4.10.3._server_mode/
- 1C technological log configuration and 60-second reload: https://kb.1ci.com/1C_Enterprise_Platform/Guides/Administrator_Guides/1C_Enterprise_8.3.27_Administrator_Guide/Chapter_6._Infobase_administration/6.14._Technological_log/6.14.1._General_information/
- 1C `logcfg.xml` event/property filters: https://kb.1ci.com/1C_Enterprise_Platform/Guides/Administrator_Guides/1C_Enterprise_8.3.27_Administrator_Guide/Appendix_3._Description_and_location_of_internal_files/3.24._logcfg.xml/3.24.2._Configuration_file_structure/
