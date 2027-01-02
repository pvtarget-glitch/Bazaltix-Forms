# Bazaltix Forms · Roadmap

0.10.0 · Карточка клиента в Hub. Администратор видит ссылки на ответы, для которых текущая CRM вернула идентификатор заказа. В карточку передаются название формы и номер ответа без содержимого полей.

0.9.0 · Поиск в Hub 0.22.0. Ответы по названию формы, идентификатору, номеру или тексту ответа. В выдаче видны только номер и название формы. Доступ имеет назначенный администратор.

0.8.0 · Центр уведомлений Hub. Forms сообщает о новых ответах. Ссылка открывает нужный ответ в форме. Поля анкеты и файлы остаются в Forms.

0.7.0 · Новые ответы для Flow.

[README](README.md) · [English](#english) · [Bazaltix](https://github.com/pvtarget-glitch/Bazaltix-Foundation/blob/main/CATALOG.md)

0.4.0 — предварительная версия для локального тестирования. Проверка в Docker на машине пользователя ещё предстоит.

- [x] **1.** Создать форму, добавить поля и сохранить черновик. Целевая установка — один контейнер с FastAPI, Vue 3 и SQLite.
- [x] **2.** Добавить перетаскивание полей, проверку ответов и условные переходы.
- [x] **3.** Публиковать форму по ссылке или на стороннем сайте. Сохранять ответы, фильтровать их и выгружать в CSV и XLSX.
- [x] **4.** Ограничить вложения, добавить защиту от спама, уведомления по почте и в Telegram.
- [x] **5.** Проверить мобильное заполнение и повторную доставку после сбоя получателя.

0.4.0 добавляет передачу конверсий в Analytics для встроенных форм.

В версии 0.3.0 доступны оформление, страницы, архив, дублирование, дневная аналитика, управление вложениями, перенос данных через .bzf и интерфейс RU/EN.

### Сценарий приёмки

Мастерская публикует форму по ссылке или встраивает её в WordPress. При выборе ремонта ноутбука клиент видит поле для модели. Мастер получает ответы и выгружает их в Excel.

Сначала проверить этот сценарий без дополнительных интеграций. После отключения связанного сервиса локальные данные должны оставаться доступными.

## English

0.4.0 is a local preview. Docker verification is pending.

- [x] **1.** Create a form, add fields and save a draft. Target a single container with FastAPI, Vue 3 and SQLite.
- [x] **2.** Add drag-and-drop fields, input validation and conditional logic.
- [x] **3.** Publish by link or embed on another site. Store, filter and export submissions as CSV and XLSX.
- [x] **4.** Limit attachments, add spam controls and support email and Telegram notifications.
- [x] **5.** Test mobile submissions and delivery retries after a receiver outage.

0.4.0 adds opt-in Analytics delivery for embedded forms.

0.3.0 adds branding, multi-step forms, archiving, duplication, daily analytics, file management, .bzf import and export, and a bilingual interface.

### Acceptance scenario

A repair shop shares a link or embeds a form in WordPress. Selecting laptop repair reveals a model field. The technician can review submissions and export them to Excel.

Verify the standalone scenario before enabling any optional integration. After disconnecting a partner, local data must remain accessible.
