# Spec Delta: services/th-orchestrator

## ADDED Requirements

### Requirement: Два PDF в пакете
`POST /api/v1/jobs/{job_id}/artifacts` SHALL принимать пакет с двумя PDF (полный и краткий отчёт) и одним XLSX; набор `kind` остаётся `{PDF, XLSX}`, а `artifact_id` и `file_path` MUST быть уникальными.

#### Scenario: Полный и краткий отчёт
- **WHEN** Workbench отправляет `offer.pdf`, `offer-summary.pdf` и `offer.xlsx`
- **THEN** квитанция принимается, контрольные суммы проверяются, а прогон переходит в `done`

#### Scenario: Только полный отчёт
- **WHEN** краткий отчёт отключён
- **THEN** квитанция с одним PDF и XLSX остаётся допустимой

### Requirement: Имена артефактов
Workbench SHALL различать PDF по `Artifact.version`: `proposal-v1` отображается как `offer.pdf`, `summary-v1` — как `offer-summary.pdf`; XLSX сохраняет имя `offer.xlsx`.

#### Scenario: Скачивание
- **WHEN** пользователь открывает карточку завершённого прогона
- **THEN** доступны ссылки на оба PDF и XLSX с разными именами
