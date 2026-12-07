# Предложение: краткий LLM-отчёт по предложению

## Why

Полный `offer.pdf` содержит весь `rule_trace` и JSON ролей, поэтому занимает 27 страниц и не читается человеком. Нужен краткий отчёт на одну страницу: проверенные цифры и связный LLM-текст по существу предложения. Модели нельзя передавать весь PDF или все evidence — только ограниченный набор фактов.

## What Changes

- Добавить артефакт `offer-summary.pdf`: одна страница, проверенные цифры из `SolverResult` и LLM-резюме.
- Сохранить полный `offer.pdf` в старом формате и генерировать оба PDF за один прогон.
- Добавить в `th-modelgw` задачу `offer_summary`, схему ответа `{summary, conditions, next_steps, confidence}` и неизменяемую версию промптов `v5`.
- Добавить настройку `MODEL_GW_SUMMARY_MODEL` (в демо — `deepseek/deepseek-v4.1-flash-1017`) и `MODEL_GW_SUMMARY_PROMPT_VERSION=v5`.
- В `th-agents` собирать ограниченный контекст (4–5 фрагментов, до ~8 тыс. символов), вызывать summary-задачу и рендерить `offer-summary.pdf`.
- При недоступности модели или маскированных значениях использовать детерминированный fallback; прогон не должен падать.
- В Workbench различать полный и краткий PDF по `Artifact.version` и показывать оба.

## Capabilities

### New Capabilities

<!-- Новых возможностей нет: расширяются существующие сервисы. -->

### Modified Capabilities

- `services/th-modelgw`: новая задача `offer_summary`, промпт `v5`, отдельная модель summary.
- `services/th-agents`: ограниченный контекст, рендер краткого PDF, fallback и сохранение полного PDF.
- `services/th-orchestrator`: приём двух PDF в пакете и стабильные имена артефактов.
- `services/th-web`: отображение и скачивание краткого и полного PDF.

## Impact

- `services/th-modelgw`: `schemas.py`, `prompts.py`, `config.py`, `application.py`, `provider.py`, `api.py`, тесты.
- `services/th-agents`: `summary.py`, `gateway.py`, `assessment.py`, `artifacts.py`, `config.py`, `api.py`, тесты.
- `services/th-orchestrator`: `artifacts.py`, `contracts/models.py`, `mvp_flow.py`, `demo_flow.py`, `workbench_flow.py`, тесты.
- `services/th-web`: без изменений кода, если UI уже показывает список артефактов; проверить оба PDF.
- `compose.yaml`, `.env.example`, `services/th-modelgw/.env.example`, `services/th-agents/.env.example`, README.
- Совместимость: полный PDF и старый контракт сохраняются; при незаданном `TH_AGENTS_SUMMARY_PROMPT_VERSION` краткий PDF не создаётся.
