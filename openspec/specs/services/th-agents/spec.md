# Агентные роли

## Purpose

`th-agents` предоставляет семь аналитических ролей по протоколу A2A 1.0: извлечение требований, право, ресурсы, смету, поставку, риск и документы. Рисковая роль вызывает `th-modelgw`, а результаты содержат доказательства, версии модели и промпта.

## Requirements

### Requirement: Agent Card и A2A
Сервис SHALL публиковать `GET /.well-known/agent-card.json` со списком семи навыков и принимать `POST /a2a` — JSON-RPC 2.0, метод `SendMessage` с ожиданием результата.

#### Scenario: Версия протокола
- **WHEN** клиент отправляет запрос без заголовка `A2A-Version: 1.0`
- **THEN** сервис отклоняет вызов как несовместимый

### Requirement: Формат задачи
Запрос SHALL содержать одну структурированную часть `data` с `task_id`, `job_id`, `agent_role`, `kb_version`, `trace_id` и объектом `input`.

#### Scenario: Рисковая задача первого релиза
- **WHEN** передаётся `kind: risk_task.v1`
- **THEN** сервис принимает `RiskTaskV1`, передаёт `trace_id` в вызов шлюза и возвращает `risk_result.v1` либо `risk_failure.v1`

#### Scenario: Проценты и источники
- **WHEN** в задаче указаны проценты и источник
- **THEN** проценты передаются десятичными строками (`"0.15"` — 0,15% в день), а `source.url` и `source.locator` задают документ и место в нём

### Requirement: Роли анализа
Сервис SHALL поддерживать роли `extraction`, `legal`, `resource`, `estimate`, `supply`, `risk` и `document` с типизированными входами и результатами.

#### Scenario: Извлечение требований
- **WHEN** роль `extraction` получает требования с координатами источника
- **THEN** результат содержит требования, уверенность и признаки `needs_review`; пустой список или пометка требуют проверки

#### Scenario: Правовая проверка
- **WHEN** роль `legal` получает режим, источник режима и оговорки
- **THEN** результат содержит переданный режим и условия для предварительной проверки

#### Scenario: Ресурсы
- **WHEN** роль `resource` получает позиции с требуемым и доступным количеством
- **THEN** результат содержит доступность и дефицит по каждой позиции

#### Scenario: Смета
- **WHEN** роль `estimate` получает валюту, цену предложения, порог маржи и позиции
- **THEN** результат содержит стоимость строк, итоговую цену и маржу; сравнение с порогом использует точное значение

#### Scenario: Поставка
- **WHEN** роль `supply` получает позиции и предложения поставщиков
- **THEN** вариант покрывает позицию, только если поставщик может поставить весь объём к указанной дате

#### Scenario: Документы
- **WHEN** роль `document` получает `solver_result` со статусом `READY` и утверждение `HumanDecision`
- **THEN** результат содержит чек-лист и проект предложения DOCX, отчёт о рисках PDF и смету XLSX

### Requirement: Рисковая оценка
Рисковая роль SHALL отправлять проверенный фрагмент в `th-modelgw` с задачей `risk_assessment` и сохранять `confidence`, `human_reason` и ссылку на источник.

#### Scenario: Причина проверки человеком
- **WHEN** модель возвращает `human_reason`
- **THEN** значение входит в `penalty_above_threshold`, `unclear_requirements` или `null`

### Requirement: Доказательства
Результаты LLM-ролей SHALL содержать `evidence` с нумерованными фрагментами; код MUST проверять существование `source_id`, а числа и даты MUST быть взяты из CSV или документа.

#### Scenario: Выдуманная ссылка
- **WHEN** ответ модели ссылается на отсутствующий фрагмент
- **THEN** результат помечается как недостоверный и не передаётся дальше как подтверждённый

### Requirement: Идемпотентность задач
Повторный `SendMessage` с тем же `task_id` и входом SHALL возвращать сохранённый результат или постоянный отказ в пределах `TH_AGENTS_TASK_TTL_SECONDS`; одновременно MUST выполняться одна оценка.

#### Scenario: Временный сбой
- **WHEN** задача завершилась временной ошибкой
- **THEN** допускается следующая попытка с тем же входом

#### Scenario: Сбой процесса
- **WHEN** процесс упал во время выполнения
- **THEN** повтор возможен после истечения аренды `TH_AGENTS_TASK_LEASE_SECONDS`

### Requirement: Событие завершения
После записи конечного результата сервис SHALL ставить событие `tender.agent.completed` версии 1 в очередь выдачи с ключом `job_id` и `event_id`, вычисленным из `task_id`.

#### Scenario: Повтор A2A
- **WHEN** клиент повторяет запрос с тем же `task_id`
- **THEN** сервис использует сохранённый результат и не создаёт новое событие

#### Scenario: Повтор после подтверждения Kafka
- **WHEN** процесс падает между подтверждением Kafka и отметкой в Redis
- **THEN** брокер может получить то же событие повторно с тем же `event_id`, а подписчики дедуплицируют его

### Requirement: Артефакты
Сервис SHALL принимать заголовок `Authorization: Bearer <TH_AGENTS_ARTIFACT_TOKEN>` для роли `document` и загрузки файлов, возвращать относительные `file_path`, версии и SHA-256 и проверять контрольную сумму перед публикацией ссылки.

#### Scenario: Неверный токен
- **WHEN** загрузка артефакта запрошена без корректного токена
- **THEN** сервис возвращает отказ `document_unauthorized`

#### Scenario: Несоответствие задания
- **WHEN** `job_id` или `kb_version` не совпадают с заданием
- **THEN** генерация файлов отклоняется

### Requirement: Требования к финальному утверждению
Для генерации файлов решение SHALL иметь `reason_code: FINAL_APPROVAL`, `decision: APPROVED` и `timeout: false`.

#### Scenario: Предварительное согласование
- **WHEN** решение не является финальным утверждением
- **THEN** документы не выпускаются

### Requirement: Классификация сбоев
Сервис SHALL возвращать `FAILED` с `kind: risk_failure.v1` и признаком `retryable`, соответствующим коду ошибки.

#### Scenario: Повторяемые ошибки
- **WHEN** код входит в `provider_unavailable`, `provider_timeout`, `gateway_timeout`, `gateway_transport_error`, `gateway_storage_unavailable`, `task_in_progress`, `task_store_unavailable` или `artifact_storage_unavailable`
- **THEN** сбой помечается как повторяемый

#### Scenario: Неповторяемые ошибки
- **WHEN** код входит в `invalid_request`, `invalid_context`, `unsafe_context`, `unsupported_prompt_version`, `task_disabled`, `provider_rejected`, `invalid_provider_response`, `invalid_gateway_response`, `task_id_conflict`, `document_unauthorized`, `approval_required` или `artifact_generation_failed`
- **THEN** сбой помечается как неповторяемый

### Requirement: Схемы и готовность
Сервис SHALL публиковать JSON Schema `risk-v1`, `agent-task` и `agent-completed` и проверять готовность процесса и Redis через `GET /healthz`.

#### Scenario: Redis недоступен
- **WHEN** `GET /healthz` не может подтвердить доступность Redis
- **THEN** проверка готовности завершается ошибкой

### Requirement: Краткий отчёт по предложению
Роль `document` SHALL дополнительно формировать `offer-summary.pdf` на одну страницу, если задан `TH_AGENTS_SUMMARY_PROMPT_VERSION`; полный `offer.pdf` и XLSX MUST сохраняться без изменений.

#### Scenario: Краткий и полный отчёт
- **WHEN** роль `document` получает `solver_result` и утверждение или narrative
- **THEN** результат содержит полный `offer.pdf` и `offer-summary.pdf`; краткий отчёт помечен `version=summary-v1`

#### Scenario: Ограниченный контекст
- **WHEN** вызывается `offer_summary`
- **THEN** модели передаются 4–5 коротких фрагментов `evidence_text` с цифрами, требованиями, проверками и рисками; полный PDF и весь `rule_trace` MUST NOT передаваться

#### Scenario: Модель недоступна
- **WHEN** `offer_summary` завершается ошибкой или возвращает маскированные значения
- **THEN** создаётся детерминированный краткий отчёт из проверенного `SolverResult`, а прогон не падает

#### Scenario: Функция отключена
- **WHEN** `TH_AGENTS_SUMMARY_PROMPT_VERSION` не задан
- **THEN** создаётся только прежний набор артефактов; поведение обратно совместимо

#### Scenario: Одна страница
- **WHEN** модель возвращает длинный `summary`
- **THEN** текст ограничивается и PDF остаётся одной страницей A4
