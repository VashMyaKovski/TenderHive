# Tasks

## 1. `th-modelgw`

- [x] 1.1 Добавить задачу `offer_summary`, схему ответа `{summary, conditions, next_steps, confidence}` и отдельную модель `MODEL_GW_SUMMARY_MODEL`.
- [x] 1.2 Добавить неизменяемую версию промптов `v5` только с `offer_summary`; `v1`–`v4` не менять.
- [x] 1.3 Добавить `MODEL_GW_SUMMARY_PROMPT_VERSION`, проверку `/readyz` и маршрутизацию задачи на summary-модель.
- [x] 1.4 Отклонять summary с `[REDACTED_...]` и покрыть это тестом.

## 2. `th-agents`

- [x] 2.1 Собирать ограниченный контекст из `SolverResult`: цифры, top-требования, проверки/риски, 2–3 источника.
- [x] 2.2 Вызывать `offer_summary` через `ModelGateway` с `TH_AGENTS_SUMMARY_PROMPT_VERSION`.
- [x] 2.3 Рендерить `offer-summary.pdf` в отдельном task_id как `version=summary-v1`.
- [x] 2.4 Сохранить полный `offer.pdf`, DOCX/XLSX и старый путь при незаданной настройке.
- [x] 2.5 Добавить детерминированный fallback и ограничение одной страницы.

## 3. Workbench и контракт

- [x] 3.1 Добавить `Artifact.display_name`: `offer-summary.pdf` для `summary-v1`, иначе прежние имена.
- [x] 3.2 Разрешить пакет из двух PDF и XLSX в `ArtifactReceipt`/`verify_package`.
- [x] 3.3 Обновить `mvp_flow`, `demo_flow`, `workbench_flow` для новых имён.
- [x] 3.4 Проверить, что UI показывает оба PDF.

## 4. Конфигурация и документация

- [x] 4.1 Добавить `OPENROUTER_SUMMARY_MODEL`, `MODEL_GW_SUMMARY_PROMPT_VERSION=v5`, `TH_AGENTS_SUMMARY_PROMPT_VERSION=v5` в примеры и Compose.
- [x] 4.2 Обновить README `th-modelgw`, `th-agents`, `th-orchestrator` и `infra/demo`.

## 5. Проверки

- [x] 5.1 `th-modelgw`: pytest, Ruff, Pyright.
- [x] 5.2 `th-agents`: pytest, Ruff, Pyright.
- [x] 5.3 `th-orchestrator`: pytest, Ruff, Pyright, контрактные тесты.
- [x] 5.4 `openspec validate --strict`, `docker compose config --quiet`, `git diff --check`.
- [x] 5.5 Живой целевой тест на данных `31520fed…`: краткий PDF — одна страница, вердикт, цена 2375 BYN, затраты 1900 BYN, маржа 20%; полный PDF сохранён.
- [ ] 5.6 Полный сквозной прогон — по команде пользователя.
