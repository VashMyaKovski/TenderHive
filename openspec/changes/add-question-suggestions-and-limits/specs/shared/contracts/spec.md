# Spec Delta: shared/contracts

## ADDED Requirements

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
