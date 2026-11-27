# Контракты TenderHive

`Job`, `Requirement`, `SolverResult`, `Artifact` и `HumanDecision` описаны как Pydantic-модели в [models.py](models.py). JSON Schema можно получить вызовом `model_json_schema()`. В контракте используются коды статусов, причин и ролей на английском. Время передаётся в UTC.

Общий запрос агента `AgentTask`, валидируемый по роли `TypedAgentTask`, результат `AgentResult` и событие `AgentCompleted` версии 1 описаны в [agent_task.py](agent_task.py). Рисковый агент также принимает `RiskTaskV1` и возвращает `RiskResultV1` или `RiskFailureV1` по [контракту первого релиза](risk_task_v1.py). Вход и результат передаются в A2A как структурированные части `data`. [Описание API и пример](../services/th-agents/README.md)

Для новых заданий передавайте `external_ref`, `updated_at`, `trace_id` и метаданные документа `mime`, `checksum` и `storage_path`. Модель читает ранее сохранённые задания с русскоязычными статусами и старым форматом документов. `HumanDecision` описывает принятое решение. Открытые карточки имеют собственное представление в оркестраторе.

| Тема Kafka | Назначение |
| --- | --- |
| `tender.job.created` | Зарегистрировано новое задание |
| `tender.stage.done` | Завершён этап обработки задания |
| `tender.agent.completed` | Зафиксирован конечный результат задачи агента с ключом `job_id` и стабильным `event_id` |
| `tender.human.required` | Требуется решение человека |
| `tender.human.decided` | Решение человека зафиксировано |
| `tender.artifacts.ready` | Артефакты готовы |

Локальные темы создаются командой `docker compose run --rm kafka-init`. Ключ сообщения содержит `job_id`. Потребители должны допускать повторную доставку события.

Формат сообщений, источники и обработка повторной доставки описаны в [README оркестратора](../services/th-orchestrator/README.md).

### CSV v1: остатки и предложения

Шаблоны: `services/th-web/wwwroot/templates/inventory.csv` и `supplier-offers.csv`.
Кодировка UTF-8 (BOM допускается), разделитель — запятая, заголовки и их порядок
должны точно соответствовать шаблону. Числа записываются с точкой, даты —
`YYYY-MM-DD`; суммы — BYN с НДС. `characteristics` может быть пустым.

Остатки: `product,unit,quantity,unit_cost_byn,characteristics`.
Предложения: `supplier,product,unit,quantity,unit_price_byn,delivery_cost_byn,additional_cost_byn,offer_date,valid_until,delivery_date,characteristics,currency`.
`valid_until` может быть пустым: это неизвестный срок, требующий подтверждения.
`currency` всегда `BYN`. Доставка и дополнительные расходы относятся к строке
предложения целиком и не являются ценой за единицу. Источник строки включает имя
файла и физический номер строки.

### MVP: один лот и семь ролей

`Job` дополнительно несёт `lot`, `document_categories`, `own_stock_absent`,
`questions`, `verification`, `preliminary`, `price_options`, `no_final_approval`
и `skip_reviews`. Все поля необязательны для старых заданий. `ClarificationQuestion`
описывает вопрос специалисту или юристу, `RoleVerification` — карточку роли,
`PriceOption` — цену с целевой маржой или в пределах бюджета. `SolverResult`
дополнен `lot_id`, `preliminary` и `price_options`; три вердикта уже заданы
`Recommendation.value`.

`EvidenceItem` в `agent_task.py` — пронумерованный фрагмент доказательства.
LLM-роли (`extraction`, `legal`, `supply`, `risk`, `document`) получают только
такие фрагменты и обязаны ссылаться на их `source_id`; код проверяет, что ссылка
существует, а число и дата взяты из CSV или документа. `Resource` и `estimate`
остаются детерминированными. `Document` формирует PDF и XLSX; `ArtifactReceipt`
поддерживает версию 1 (DOCX+PDF+XLSX) и версию 2 (PDF+XLSX).
