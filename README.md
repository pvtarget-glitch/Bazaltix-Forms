<img src="assets/logo.svg" alt="Bazaltix Forms" width="64">

# Bazaltix Forms

**0.1.0 · Предварительная версия** · [English](#english) · [Roadmap](ROADMAP.md) · [MIT](LICENSE)

Конструктор форм для небольших команд. Опубликуйте анкету по ссылке или вставьте на сайт через iframe. Ответы остаются на вашем сервере в SQLite. При желании подключите [Bazaltix CRM](https://github.com/pvtarget-glitch/Bazaltix-CRM) для создания заказов.

![Конструктор с формой мастерской](assets/editor.png)

## Запуск в Linux

Понадобятся Git, OpenSSL, Docker Engine и Docker Compose v2. На первом запуске скачиваются зависимости. Интерфейс работает без внешних CDN. В итоговом контейнере используются Python 3.12, FastAPI и локальная сборка Vue 3.

```bash
cd ~/Projects
git clone https://github.com/pvtarget-glitch/Bazaltix-Forms.git
cd Bazaltix-Forms
./setup.sh
```

Если каталог уже клонирован, выполните в нём `git pull --ff-only && ./setup.sh`. При первом запуске скрипт создаёт файл .env с правами 600 и выводит пароль. Повторный запуск сохраняет настройки. Для смены пароля измените ADMIN_PASSWORD в .env (минимум 16 символов) и снова выполните `./setup.sh`.

Откройте [127.0.0.1:8090](http://127.0.0.1:8090), введите пароль. В шапке появится v0.1.0. Для проверки сервиса выполните `curl -fsS http://127.0.0.1:8090/api/health`. Если порт занят, добавьте `FORMS_PORT=8091` в .env и перезапустите скрипт.

## Первая форма за пять шагов

1. Нажмите **Новая форма → Шаблон мастерской**. При выборе «Ноутбук» в предпросмотре появится поле для модели. [Пример на телефоне](assets/mobile.png).
2. Настройте поля. Доступны имя, телефон, электронная почта, строка, многострочный текст, список и флажок. Перетащите заголовок или используйте стрелки. Для условия выберите предшествующий список и нужный вариант.
3. Нажмите **Сохранить** для черновика или **Опубликовать**. Сохранение черновика не изменяет текущую публикацию. До 30 полей и до 30 вариантов на список.
4. На вкладке **Поделиться** скопируйте ссылку или HTML. Для длинной анкеты подберите высоту iframe. При снятии с публикации ссылка перестаёт принимать ответы, история сохраняется.
5. Отправьте пробный ответ, откройте **Ответы → Обновить**. Поиск работает по значениям полей. CSV и Excel включают все совпадения. После переименования поля старые ответы сохраняют исходную подпись.

## Подключение CRM по желанию

Используйте CRM 1.1.0-beta.1 или совместимую сборку. Владелец открывает **Интеграции → API и Webhooks**, создаёт источник `forms` с единственным правом **Создавать заказы** и сохраняет ключ. У каждой установки Forms должно быть своё имя источника.

Если оба проекта работают в Docker на одном хосте, найдите сеть веб-интерфейса CRM.

```bash
docker network ls --format '{{.Name}}' | grep -i bazaltix
```

Запишите в .env Forms параметры ниже, сохранив ADMIN_PASSWORD. Подставьте имя сети CRM с суффиксом _default и фактический ключ. Адрес api указывает на сервис API в compose.yaml CRM.

```dotenv
CRM_NETWORK=bazaltix-crm_default
CRM_URL=http://api:3000
CRM_KEY=ваш_ключ
```

Выполните `./setup.sh`. При наличии CRM_NETWORK скрипт добавляет compose.crm.yaml. Для CRM на другом сервере оставьте CRM_NETWORK пустым и используйте HTTPS-адрес веб-интерфейса без /api. Для локальной проверки без контейнеров допустим HTTP на 127.0.0.1. Не указывайте localhost для соседнего контейнера.

Включите **Создавать заказы в CRM** и опубликуйте изменения. Нужны ровно по одному обязательному полю типа «Имя» и «Телефон» без условий. Настройки в редакторе показывают наличие конфигурации. Фактический результат смотрите в ответах после обновления.

- Передаются название опубликованной формы, имя, телефон, UUID и время события. Остальные ответы доступны только в Forms. Уже сохранённые локальные ответы автоматически не отправляются.
- Ответ и событие записываются вместе. Фоновая отправка использует POST /api/v1/events и постоянный ID. При таймауте, 429 или 5xx предусмотрено до пяти повторов. После последней ошибки доступна ручная отправка. При замене ключа сохраните имя источника в CRM для защиты от дубликатов.
- Очередь привязана к адресу CRM на момент публикации. При смене адреса обновите публикацию. Старые события ожидают исходный адрес. Перед заменой организации на том же адресе разберите её очередь.
- Чтобы прекратить передачу новых заявок, снимите флажок и опубликуйте заново. Для полного отключения удалите значения CRM_KEY, CRM_URL и CRM_NETWORK, перезапустите Forms и отзовите ключ в CRM. Ответы сохранятся.

## Эксплуатация

Версия предназначена для локальной проверки. Один администратор, один процесс Uvicorn, сессия на 12 часов в текущей вкладке. Перезапуск сбрасывает сессии. Порт по умолчанию доступен только на этом компьютере. Ссылка с 127.0.0.1 на телефоне ведёт на сам телефон.

Для внешнего сайта нужен HTTPS-прокси. Открывайте только /f/, /api/public/, /static/ и /logo.svg, ограничьте размер тела до 128 КиБ и частоту запросов. Администратор должен использовать защищённый доступ. Вставляйте в сайт адрес публичного домена. При работе через прокси приложение по умолчанию видит его IP, поэтому базовые лимиты (60 отправок и 10 входов за минуту на IP) могут стать общими. Публичный приём не защищён полноценной антиспам-системой.

Данные в томе responses хранятся до удаления вручную. Не запускайте `docker compose down -v`, если они нужны. CSV и XLSX содержат данные клиентов. Экспорт не заменяет резервную копию. Сохраните базу командой из каталога проекта и отдельно защитите .env.

```bash
umask 077
docker compose exec -T forms python -c 'import sqlite3,sys; c=sqlite3.connect("data/forms.db"); b=sqlite3.connect(":memory:"); c.backup(b); sys.stdout.buffer.write(b.serialize())' > "forms-$(date +%Y%m%d-%H%M%S).sqlite"
```

## Разработка

```bash
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
npm install --prefix .venv/ui --ignore-scripts vue@3.5.28
cp .venv/ui/node_modules/vue/dist/vue.global.prod.js static/vue.js
python -m unittest -v
export ADMIN_PASSWORD="$(openssl rand -hex 16)"
echo "$ADMIN_PASSWORD"
uvicorn main:app --host 127.0.0.1 --port 8090 --no-access-log
```

При запуске вне Docker переменные берутся из окружения процесса. Стили и значок из [Foundation](https://github.com/pvtarget-glitch/Bazaltix-Foundation) включены в проект. Манифест доступен на /.well-known/bazaltix.json.

## English

**0.1.0 preview** · Self-hosted form builder with a Russian interface, conditional fields, link and iframe publishing, local SQLite storage, CSV and XLSX exports. Run `./setup.sh` with Docker Compose v2 and OpenSSL, then open http://127.0.0.1:8090 and use the generated password. Keep .env private. This single-admin preview defaults to loopback. Use a protected HTTPS deployment for external access.

CRM is optional. Configure CRM_URL and CRM_KEY with orders:create permission, then enable order creation per form and publish. Only the title, name, phone and event metadata leave Forms. A failed delivery does not discard the local response.

## Bazaltix

[Каталог приложений · Application catalog](https://github.com/pvtarget-glitch/Bazaltix-Foundation/blob/main/CATALOG.md)

[Foundation](https://github.com/pvtarget-glitch/Bazaltix-Foundation) · [CMS](https://github.com/pvtarget-glitch/Bazaltix-CMS) · [CRM](https://github.com/pvtarget-glitch/Bazaltix-CRM) · [Docs](https://github.com/pvtarget-glitch/Bazaltix-Docs) · [Desk](https://github.com/pvtarget-glitch/Bazaltix-Desk) · [Portal](https://github.com/pvtarget-glitch/Bazaltix-Portal) · [Analytics](https://github.com/pvtarget-glitch/Bazaltix-Analytics) · [Monitor](https://github.com/pvtarget-glitch/Bazaltix-Monitor) · [Hub](https://github.com/pvtarget-glitch/Bazaltix-Hub) · [Flow](https://github.com/pvtarget-glitch/Bazaltix-Flow)
