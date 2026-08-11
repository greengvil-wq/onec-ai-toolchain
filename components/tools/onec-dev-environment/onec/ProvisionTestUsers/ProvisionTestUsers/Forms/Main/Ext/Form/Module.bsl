&НаКлиенте
Процедура OnOpen(Отказ)
	Отказ = Истина;
	ResultPath = "";
	ResultData = Новый Структура;

	Попытка
		Reader = Новый ЧтениеJSON;
		Reader.ОткрытьФайл(ПараметрЗапуска);
		InputData = ПрочитатьJSON(Reader);
		Reader.Закрыть();

		ResultPath = InputData.resultPath;
		UpdatedUsers = Новый Массив;

		Для Каждого UserDescription Из InputData.users Цикл
			User = ПользователиИнформационнойБазы.НайтиПоИмени(UserDescription.name);
			Если User = Неопределено Тогда
				ВызватьИсключение "Required infobase user was not found: " + UserDescription.name;
			КонецЕсли;

			User.АутентификацияСтандартная = Истина;
			User.Пароль = UserDescription.password;
			User.ПоказыватьВСпискеВыбора = Истина;
			User.Записать();
			UpdatedUsers.Добавить(UserDescription.name);
		КонецЦикла;

		ResultData = Новый Структура("schemaVersion,success,updatedUsers", 1, Истина, UpdatedUsers);
	Исключение
		ResultData = Новый Структура("schemaVersion,success,error", 1, Ложь, КраткоеПредставлениеОшибки(ИнформацияОбОшибке()));
	КонецПопытки;

	Если ЗначениеЗаполнено(ResultPath) Тогда
		Writer = Новый ЗаписьJSON;
		Writer.ОткрытьФайл(ResultPath, КодировкаТекста.UTF8);
		ЗаписатьJSON(Writer, ResultData);
		Writer.Закрыть();
	КонецЕсли;

	ЗавершитьРаботуСистемы(Ложь);
КонецПроцедуры
