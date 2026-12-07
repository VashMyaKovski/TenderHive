# Spec Delta: services/th-agents

## ADDED Requirements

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
