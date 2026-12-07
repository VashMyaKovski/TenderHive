# Spec Delta: services/th-modelgw

## ADDED Requirements

### Requirement: Задача `offer_summary`
Шлюз SHALL поддерживать задачу `offer_summary`, возвращающую `{kind, summary, conditions, next_steps, confidence}` и использующую отдельную модель `MODEL_GW_SUMMARY_MODEL` (алиас `OPENROUTER_SUMMARY_MODEL`).

#### Scenario: Успешный краткий отчёт
- **WHEN** `POST /api/v1/invoke` получает `task=offer_summary`, `prompt_version=v5` и 4–5 фрагментов `evidence_text`
- **THEN** ответ содержит `kind=offer_summary`, связный `summary`, списки `conditions` и `next_steps`, а `confidence` совпадает с полем ответа

#### Scenario: Модель summary не задана
- **WHEN** `MODEL_GW_SUMMARY_MODEL` пуст
- **THEN** для `offer_summary` используется основная chat-модель, а остальные задачи не меняются

#### Scenario: Маскированное значение
- **WHEN** модель возвращает `[REDACTED_...]` в `summary`, `conditions` или `next_steps`
- **THEN** шлюз отвечает `invalid_provider_response`, и вызывающий сервис использует детерминированный fallback

### Requirement: Промпт `v5`
Шлюз SHALL регистрировать неизменяемую версию промптов `v5`, содержащую только `offer_summary`; `v1`–`v4` MUST оставаться неизменными. `MODEL_GW_SUMMARY_PROMPT_VERSION` выбирает версию, а `GET /readyz` проверяет её доступность.

#### Scenario: Проверка готовности
- **WHEN** вызывается `GET /readyz`
- **THEN** проверяются активная версия, версия подсказок и версия краткого отчёта

#### Scenario: Неподдерживаемая версия
- **WHEN** запрос `offer_summary` указывает версию, отличную от `MODEL_GW_SUMMARY_PROMPT_VERSION`
- **THEN** сервис возвращает `422 unsupported_prompt_version` до вызова провайдера
