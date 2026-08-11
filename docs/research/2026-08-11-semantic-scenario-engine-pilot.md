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
- снимок серверных сеансов до запуска и точечная очистка новых WebClient-сеансов тестовых пользователей через `rac`.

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

Следующий этап — fixture manager и устойчивые действия 1С. Release gate пока не считается полным: требуется процессно-ограниченный технологический журнал и автоматическая классификация событий журнала регистрации.

## Источники

- Playwright BrowserContext: https://playwright.dev/python/docs/api/class-browsercontext
- Playwright locators: https://playwright.dev/python/docs/locators
- Playwright Trace Viewer: https://playwright.dev/python/docs/trace-viewer-intro
- Vanessa Automation: https://github.com/Pr-Mex/vanessa-automation
- 1C file-mode scheduled jobs and `allowexecutescheduledjobs`: https://kb.1ci.com/1C_Enterprise_Platform/Guides/Developer_Guides/1C_Enterprise_8.3.22_Developer_Guide/Chapter_19._Job_feature/19.4._Executing_background_jobs_in_different_environments/19.4.1._File_mode/
- 1C standalone server `--schedule-jobs=deny`: https://kb.1ci.com/1C_Enterprise_Platform/Guides/Administrator_Guides/1C_Enterprise_8.3.27_Administrator_Guide/Appendix_4._Startup_command_lines_of_system_components_and_description_of_additional_utilities/4.10._Standalone_server_administration_utility__ibcmd_/4.10.3._server_mode/
