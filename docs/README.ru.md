<p align="center">
  <img src="../assets/hero-banner.jpg" alt="agy-trim: хуки и Sidecar HUD для Antigravity и Gemini CLI" width="100%" />
</p>

# agy-trim

Детерминированные lifecycle-хуки и локальный read-only Sidecar HUD для **Google Antigravity (`agy`)** и **Gemini CLI**.

[English](../README.md) | Русский

## Зачем

Markdown-правила в `AGENTS.md` или `CLAUDE.md` работают в начале чата, но под нагрузкой контекста агент начинает их игнорировать. Тяжёлые мультиагентные харнессы пытаются решить это тысячами токенов инструкций, ещё быстрее сжигая 5-часовую и недельную квоты.

`agy-trim` переносит защиту от зацикливаний, проверку тестов и guardrails из текста промптов в быстрые хуки на Python 3 stdlib:

- **~170 токенов** постоянных правил (`0.9%` от лимита 20k правил Antigravity)
- **0 внешних зависимостей** (только стандартная библиотека Python 3.9+, без `npm` и `pip`)
- **0 сетевых запросов** (100% локально, HUD слушает только `127.0.0.1`)
- **Только официальные Plugin, Sidecar и Extension API** (без account-switchers и патчей клиента)

## Установка

### Google Antigravity (`agy`)

```bash
agy plugin install https://github.com/SomeStay07/agy-trim
```

### Gemini CLI (`gemini`)

```bash
git clone https://github.com/SomeStay07/agy-trim
gemini extensions link ./agy-trim/gemini-cli
```

## Что делают хуки и HUD

- **Sidecar HUD (`127.0.0.1`, read-only):** показывает реальный размер `transcriptPath` (зелёный <180k, жёлтый 180k-235k, красный >=235k), позицию в 10-ходовом цикле кэша AGY, возраст кэша (`HOT <5m`, `WARM <1h`, `COLD >1h`) и счётчик заблокированных циклов.
- **Защита от рекурсивных субагентов (`/boost`):** блокирует спавн вложенных субагентов в том же воркспейсе, запрашивает подтверждение на `define_subagent(EnableSubagentTools=true)`, ограничивает спавн 3 разами за ход и ловит точные дубли `(роль + промпт)`.
- **Circuit Breaker:** останавливает на 1-м повторе невосстановимые ошибки авторизации (`exit status 41`, не ломая юнит-тесты с моком `401`), а также 3x одинаковые падения команд/правок и 4x повторные чтения одного файла.
- **Cache-aware контроль контекста:** проверяет реальный размер `transcriptPath` на старте хода (`invocationNum == 0`) и не рвёт горячий Prompt Cache раньше времени.
- **Evidence-Gated `Stop`:** не даёт завершить работу после правки кода без зелёного теста/линтера (лимит 1 повтор, правки только документации игнорируются; автодетект TS/JS, Python, Rust, Go, Flutter/Dart и Makefile).
- **Offline Quota Doctor (`python3 core/doctor.py . --sessions --redact`):** проверяет `.antigravityignore`, суммарный вес правил (workspace + `~/.gemini/config/`), дубли имён правил, MCP-конфиги и локальные транскрипты >240k токенов.

Полная документация и FAQ находятся в [README.md](../README.md).
