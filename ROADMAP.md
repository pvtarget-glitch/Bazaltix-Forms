# Bazaltix Forms · Roadmap

[README](README.md) · [English](#english) · [Bazaltix](https://github.com/pvtarget-glitch/Bazaltix-Foundation/blob/main/CATALOG.md)

Порядок работ предварительный. Дата выпуска не назначена.

- [ ] **1.** Создать форму, добавить поля и сохранить черновик. Целевая установка — один контейнер с FastAPI, Vue 3 и SQLite.
- [ ] **2.** Добавить перетаскивание полей, проверку ответов и условные переходы.
- [ ] **3.** Публиковать форму по ссылке или на стороннем сайте. Сохранять ответы, фильтровать их и выгружать в CSV и XLSX.
- [ ] **4.** Ограничить вложения, добавить защиту от спама, уведомления по почте и в Telegram.
- [ ] **5.** Проверить мобильное заполнение и повторную доставку после сбоя получателя.

### Сценарий приёмки

Мастерская публикует форму по ссылке или встраивает её в WordPress. При выборе ремонта ноутбука клиент видит поле для модели. Мастер получает ответы и выгружает их в Excel.

Сначала проверить этот сценарий без дополнительных интеграций. После отключения связанного сервиса локальные данные должны оставаться доступными.

## English

The order is provisional. No release date has been set.

- [ ] **1.** Create a form, add fields and save a draft. Target a single container with FastAPI, Vue 3 and SQLite.
- [ ] **2.** Add drag-and-drop fields, input validation and conditional logic.
- [ ] **3.** Publish by link or embed on another site. Store, filter and export submissions as CSV and XLSX.
- [ ] **4.** Limit attachments, add spam controls and support email and Telegram notifications.
- [ ] **5.** Test mobile submissions and delivery retries after a receiver outage.

### Acceptance scenario

A repair shop shares a link or embeds a form in WordPress. Selecting laptop repair reveals a model field. The technician can review submissions and export them to Excel.

Verify the standalone scenario before enabling any optional integration. After disconnecting a partner, local data must remain accessible.
