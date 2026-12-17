"""Translate static UI literals only. Never rewrite user-submitted content."""
TEXT = {
'Стабильность за 7 дней':'7-day stability','Скачать JSON':'Download JSON','Пока нет замеров.':'No samples yet.',
'Зависшие заявки max':'Stuck requests max','Нет данных':'No data','Разрывы':'Disconnects','Часы':'Hours','Замеры':'Samples',
'Роль до проверки':'Initial role','Роль после проверки':'Verified role','Роль модератора':'Moderator role',
'Канал проверки':'Review channel','Проверить права':'Check permissions','Выберите из списка':'Choose an option',
'Не выбран':'None','Недоступно · ':'Unavailable · ','Получаем список из Discord…':'Loading Discord options…',
'Проверяем права…':'Checking permissions…','Проверка недоступна.':'Check unavailable.',
'Запустите бота и обновите список. Отображены сохранённые ID.':'Start the bot and refresh. Showing saved IDs.',
'Скачать CSV':'Download CSV','Предыдущий период':'Previous period','Решений':'Decisions',
'Обзор ↑':'Overview ↑','Настроить виджеты':'Choose widgets',
'Сверка заявок задерживается более 3 минут':'Reconciliation overdue by over 3 minutes',
'Ошибка резервного копирования':'Backup failed','перезапусков':'restarts',
'Проверьте data/servers.json и обновите страницу.':'Check data/servers.json and reload the page.',
'Проверить систему':'Run checks','Проверить GitHub':'Check GitHub',
'Создать копию':'Back up','Проверить копию':'Verify backup','Завершить':'Revoke','Простой, с':'Idle, s','Доступ':'Role','Сессия':'Session',
'Период':'Period','24 часа':'24 hours','7 дней':'7 days','30 дней':'30 days','Среднее ожидание':'Average wait',
'Управление ботом':'Bot dashboard','Выйти':'Sign out','Подключение к панели…':'Connecting…',
'Запустить':'Start','Перезапустить':'Restart','Остановить':'Stop',
'Состояние бота':'Bot status','Последние 5 минут':'Last 5 minutes',
'Задержки':'Latency','До 60 минут · мс':'Up to 60 minutes · ms',
'Операция':'Operation','Последняя':'Latest','Мин.':'Min','Средняя':'Mean','Макс.':'Max','Замеров':'Samples',
'В 95% замеров задержка не превышала p95. Прочерк означает, что данных ещё нет. Gateway измеряется по последнему доступному значению каждые 5 секунд.':'95% of samples are at or below p95. A dash means no measurements. Gateway samples use the latest heartbeat every 5 seconds.',
'За всё время на этом сервере':'All time on this server','Заявки':'Requests','Последняя резервная копия':'Latest backup',
'Решения':'Decisions','Ошибки и предупреждения':'Events','Настройки':'Settings','Обновить':'Refresh',
'Поиск по ID, причине или сообщению':'Search by ID, reason or message','Все уровни':'All levels',
'Режим проверки':'Mode','Самостоятельный вход':'Self join','Комната ожидания':'Waiting room',
'Основной канал':'Main channel','Канал напоминаний':'Reminder channel','Параллельные загрузки':'Concurrent uploads',
'Сохранить':'Save','Изменения вступят в силу после перезапуска бота.':'Restart the bot to apply changes.',
'Журнал панели':'Panel log','Автопрокрутка':'Auto-scroll','Процессор':'CPU','Память':'Memory',
'Время работы':'Uptime','Ждут записи':'Awaiting audio','На проверке':'Under review','Одобрено':'Approved',
'Отклонено':'Rejected','Отменено':'Cancelled','Цикл событий':'Event loop','База заявок':'Database',
'Подтверждение команды':'Acknowledgement','Подача заявки':'Submission','Решение модератора':'Decision',
'Публикация кнопки':'Publish button','Ошибка · повтор через 5 минут':'Error · retry in 5 minutes',
'Ожидание подтверждения процесса…':'Waiting for process…','Управление через службу · автозапуск выключен':'Managed service · manual start',
'Бот запущен отдельно. Управление процессом и журнал доступны в его службе или терминале.':'External process. Use its service or terminal for logs and controls.',
'Discord подключён':'Discord connected','Процесс бота запущен':'Bot running','Процесс бота остановлен':'Bot stopped',
'Записей пока нет.':'No records yet.','Панель недоступна':'Dashboard unavailable','Не удалось выполнить действие. Проверьте журнал.':'Action failed. Check logs.',
'Заявка':'Request','Когда':'Time','Участник':'Member','Модератор':'Moderator','Решение':'Decision',
'Причина':'Reason','Уровень':'Level','Источник':'Source','Сообщение':'Message','Нет записей':'No records',
'Решения · до 100 записей':'Decisions · latest 100','Журнал бота · до 200 событий':'Events · latest 200',
'Настройки бота':'Bot settings','Загрузка…':'Loading…','Не удалось загрузить данные.':'Unable to load data.',
'Не удалось сохранить настройки.':'Unable to save settings.','Очередь':'Queue','Участники':'Members',
'Модераторы':'Moderators','Возраст, мин':'Minutes','Открыть':'Open','Назначено':'Assigned',
'Аналитика':'Analytics','Диагностика':'Diagnostics','Безопасность':'Security','Копии':'Backups',
'Тема':'Theme','Статус':'Status','Всего':'Total','ru-RU':'en-US',' МиБ':' MiB',' мс':' ms',' ч ':' h ',' мин':' min',
'Поиск':'Search','Вход':'Sign in','Пользователь':'User','Код из приложения':'Authenticator code',
'Пароль показан в терминале на компьютере с панелью.':'The password appears in the panel terminal.',
'Пароль':'Password','Войти':'Sign in','Проверьте данные входа и код.':'Check your credentials and code.',
'Повторите через минуту.':'Try again in one minute.'
}


def english(html):
    html = html.replace('lang="ru"', 'lang="en"')
    for key in sorted(TEXT, key=len, reverse=True):
        html = html.replace(key, TEXT[key])
    return html
