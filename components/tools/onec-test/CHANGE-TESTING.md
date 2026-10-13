# Проверка кода, созданного в текущей задаче

Этот контур не считает старую зелёную регрессию доказательством качества нового кода.

## Обязательная цепочка

1. Перед изменениями `Start-OnecChangeTask.ps1` фиксирует снимок `src/cf` и `src/tests`.
2. После разработки `Test-OnecChangeTask.ps1` вычисляет точный состав изменений относительно снимка.
3. Изменение прикладного кода блокируется, если тест не добавлен/не указан явно и нет обоснованного исключения.
4. `Invoke-OnecChangeTask.ps1` загружает только файлы прикладного кода текущей задачи, полностью обновляет тестовое расширение и запускает YAxUnit.
5. Проверка JUnit требует одновременно:
   - наличия каждого нового или явно указанного теста;
   - отсутствия ошибок, падений и пропусков;
   - числа выполненных тестов не меньше числа тестов, зарегистрированных в текущем исходном коде.
   - корневого элемента `testsuite` или `testsuites` и непротиворечивых счётчиков с дочерними `failure`, `error` и `skipped`.

Идентификатор ожидаемого теста сопоставляется точно после нормализации регистра и пробелов. Допустимы `name` либо `classname::name`; параметры являются частью имени и также должны совпасть. Частичное совпадение не подтверждает покрытие.

Пароли не передаются параметрами командной строки верхнего уровня и не хранятся в Git. Скрипты принимают путь к локальному DPAPI-файлу `PSCredential`.

## Пример

```powershell
$Task = "C:\local-runtime\tasks\approval-42"

.\tools\onec_test_support\Start-OnecChangeTask.ps1 `
    -Repository $PWD `
    -TaskDirectory $Task

# Разработка прикладного кода и тестов.

.\tools\onec_test_support\Invoke-OnecChangeTask.ps1 `
    -Repository $PWD `
    -TaskDirectory $Task `
    -DesignerExe "C:\Program Files\1cv8\current\bin\1cv8.exe" `
    -EnterpriseExe "C:\Program Files\1cv8\current\bin\1cv8c.exe" `
    -InfobaseKind Server `
    -Infobase "server\development_base" `
    -CredentialFile "C:\local-runtime\credentials\admin.credential.xml" `
    -TestExtensionDirectory "$PWD\src\tests\Approval" `
    -TestExtensionName "ТестыПроекта"
```

Имена серверов, баз, пользователей и локальные пути задаются только в локальных настройках потребителя.
