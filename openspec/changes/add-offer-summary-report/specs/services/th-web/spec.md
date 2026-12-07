# Spec Delta: services/th-web

## ADDED Requirements

### Requirement: Краткий и полный отчёт
Дашборд SHALL показывать в карточке завершённого прогона оба PDF: краткий `offer-summary.pdf` и полный `offer.pdf`, а также `offer.xlsx`.

#### Scenario: Оба отчёта доступны
- **WHEN** прогон завершён и содержит два PDF
- **THEN** пользователь видит отдельные кнопки «Скачать offer-summary.pdf» и «Скачать offer.pdf»

#### Scenario: Краткий отчёт отключён
- **WHEN** прогон содержит только полный PDF и XLSX
- **THEN** дашборд показывает прежний набор артефактов без ошибок
