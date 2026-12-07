# Общие контракты TenderHive

## Purpose

Описывает общие модели Python и C#, статусы, коды причин, темы Kafka и форматы CSV, которыми обмениваются сервисы TenderHive. Контракты фиксируют совместимость старых заданий и новых сценариев MVP с одним лотом и семью ролями.

## Requirements

### Requirement: Модель задания
Система SHALL описывать задание моделью `Job` с идентификатором, ключом идемпотентности, источником (`mail`, `telegram`, `web`), статусом, версией базы знаний, списком лотов, документами, профилем, временем создания и обновления.

#### Scenario: Новое задание
- **WHEN** клиент передаёт `external_ref`, `updated_at`, `trace_id` и метаданные документов `mime`, `checksum`, `storage_path`
- **THEN** контракт принимает задание с UTC-временем и полным набором метаданных документов

#### Scenario: Старое задание с русским статусом
- **WHEN** сохранённое задание содержит статус `принято`, `обрабатывается`, `ожидает уточнения`, `ожидает решения человека`, `завершено` или `ошибка`
- **THEN** модель нормализует его в `ACCEPTED`, `PROCESSING`, `NEEDS_CLARIFICATION`, `WAITING_HUMAN`, `DONE` или `ERROR`

### Requirement: Статусы, причины и роли
Контракты SHALL фиксировать английские коды статусов `ACCEPTED`, `PROCESSING`, `NEEDS_CLARIFICATION`, `WAITING_HUMAN`, `DONE`, `ERROR`, причин остановки `PENALTY_ABOVE_THRESHOLD`, `LOW_MARGIN`, `RESOURCE_GAP`, `UNCLEAR_REQUIREMENTS`, `NO_SOLUTION`, `FINAL_APPROVAL` и ролей `LAWYER`, `DIVISION_HEAD`, `SUPPLY`, `TENDER_SPECIALIST`, `ADMINISTRATOR`.

#### Scenario: Решение человека
- **WHEN** фиксируется `HumanDecision`
- **THEN** он содержит причину, роль, вопрос, срок, признак таймаута, решение `APPROVED`, `REJECTED` или `NEEDS_INFO`, комментарий и время решения в UTC

### Requirement: Результат решателя
Контракт SHALL описывать `SolverResult` со статусом `READY`, `INCOMPLETE` или `NO_SOLUTION`, требованиями, соответствием, ресурсами, сметой, рисками, рекомендацией, планом, объяснением, артефактами и причинами остановки.

#### Scenario: Рекомендация по участию
- **WHEN** решатель возвращает рекомендацию
- **THEN** значение входит в `PARTICIPATE`, `PARTICIPATE_WITH_CONDITIONS` или `NOT_PARTICIPATE`, а условия перечислены отдельно

### Requirement: Задача и результат агента
Система SHALL описывать общую задачу `AgentTask` с `task_id`, `job_id`, `kb_version`, `trace_id`, `agent_role` и типизированным `input`, результат `AgentResult` и событие `AgentCompleted` версии 1.

#### Scenario: Типизированная задача роли
- **WHEN** передаётся задача с ролью `risk`, `legal`, `resource`, `estimate`, `supply`, `extraction` или `document`
- **THEN** `TypedAgentTask` выбирает соответствующую модель входа по дискриминатору `agent_role`

#### Scenario: Чужое задание в результате
- **WHEN** `AgentResult.job_id` не совпадает с заданием запроса или `task_id` повторяется
- **THEN** валидация отклоняет запрос

### Requirement: Доказательства и ссылки на источники
Агентные входы SHALL передавать нумерованные `EvidenceItem` с `source_id`, текстом, категорией и, при наличии, документом, страницей, строкой CSV или структурированным источником; LLM-роли MUST ссылаться только на существующие `source_id`.

#### Scenario: Ссылка на несуществующий фрагмент
- **WHEN** результат роли ссылается на `source_id`, которого нет во входе
- **THEN** результат отклоняется как недостоверный

### Requirement: Темы Kafka
Контракты SHALL фиксировать темы `tender.job.created`, `tender.stage.done`, `tender.agent.completed`, `tender.human.required`, `tender.human.decided`, `tender.artifacts.ready`; ключ сообщения MUST содержать `job_id`, а потребители MUST допускать повторную доставку.

#### Scenario: Повторная доставка
- **WHEN** брокер повторно доставляет событие с тем же `event_id`
- **THEN** потребитель дедуплицирует его по этому идентификатору

### Requirement: Расширения MVP
`Job` SHALL поддерживать необязательные поля `lot`, `document_categories`, `own_stock_absent`, `questions`, `verification`, `preliminary`, `price_options`, `no_final_approval` и `skip_reviews` без нарушения совместимости старых заданий.

#### Scenario: Один лот
- **WHEN** задание создаётся для MVP
- **THEN** `lot` содержит идентификатор одного лота, а общие условия закупки применяются к этому лоту

#### Scenario: Старое задание без полей MVP
- **WHEN** загружается задание, сохранённое до появления полей MVP
- **THEN** отсутствующие поля получают значения по умолчанию и задание остаётся читаемым

### Requirement: CSV v1 остатков и предложений
Контракты SHALL фиксировать шаблоны CSV v1: UTF-8 с необязательным BOM, разделитель — запятая, точный порядок колонок, числа с точкой, даты `YYYY-MM-DD`, суммы BYN с НДС.

#### Scenario: Остатки
- **WHEN** загружается файл остатков
- **THEN** он содержит колонки `product`, `unit`, `quantity`, `unit_cost_byn`, `characteristics`

#### Scenario: Предложения поставщиков
- **WHEN** загружается файл предложений
- **THEN** он содержит колонки `supplier`, `product`, `unit`, `quantity`, `unit_price_byn`, `delivery_cost_byn`, `additional_cost_byn`, `offer_date`, `valid_until`, `delivery_date`, `characteristics`, `currency`

#### Scenario: Неизвестный срок действия
- **WHEN** `valid_until` пуст
- **THEN** срок считается неизвестным и требует подтверждения человеком

### Requirement: Паритет Python и C# контрактов
Общие DTO SHALL быть синхронизированы между `contracts/` и `services/TenderHive.Contracts`, включая источники, статусы, коды причин, роли, темы событий и поля MVP.

#### Scenario: Имена полей JSON
- **WHEN** C#-сервис сериализует DTO
- **THEN** имена полей остаются в `snake_case` (`job_id`, `reason_code`, `kb_version`) и совпадают с Python-контрактом

### Requirement: Контракт подсказки ответа
Контракты SHALL описывать необязательную подсказку вопроса с полями `available`, `answer`, `origin`, `confidence`, `source_ids` и `missing`; старые задания и прогоны без подсказки MUST оставаться читаемыми.

#### Scenario: Старый прогон
- **WHEN** загружается сохранённый прогон без полей подсказки
- **THEN** вопрос читается как открытый, а подсказка считается отсутствующей

#### Scenario: Происхождение подсказки
- **WHEN** подсказка сформирована правилом или моделью
- **THEN** `origin` равен `RULE` или `MODEL`, а `confidence` и `source_ids` заполнены по фактическому источнику

#### Scenario: Паритет Python и C#
- **WHEN** Workbench отдаёт вопрос с подсказкой
- **THEN** C#-DTO шлюза содержит те же имена полей в `snake_case` и те же типы

#### Scenario: Отсутствующие данные
- **WHEN** подсказка недоступна
- **THEN** `available=false`, `answer` пуст, а `missing` перечисляет недостающие сведения
