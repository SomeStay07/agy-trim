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

## Что делают хуки и HUD (v0.4)

- **Sidecar HUD (`127.0.0.1`, read-only):** читает точные поля модели (`input_tokens`, `cache_read_tokens`, `output_tokens`, `model`) из `transcript.jsonl`, показывает реальный контекст (зелёный <180k, жёлтый 180k-235k, красный >=235k), точный Prompt-Cache Hit Rate %, встроенный SVG-график cached vs fresh токенов за 12 шагов, счётчик компакций и заблокированных циклов.
- **Защита от рекурсивных субагентов (`/boost`):** блокирует спавн вложенных субагентов в том же воркспейсе, запрашивает подтверждение на `define_subagent(EnableSubagentTools=true)`, ограничивает спавн 3 разами за ход и ловит точные дубли `(роль + промпт)`.
- **Защита честности тестов и маскированных пайпов:** запрашивает подтверждение при добавлении `.skip()` / `@pytest.mark.skip` / `#[ignore]` / `t.Skip()` или удалении ассертов при падающих тестах; не засчитывает `pytest || true` и `pytest | tail` без `pipefail`.
- **Щит от случайного чтения lock-файлов и гигантских файлов:** блокирует чтение без `StartLine`/`EndLine` для `package-lock.json`, `pnpm-lock.yaml`, `Cargo.lock`, `*.min.js` и файлов >200 KB.
- **Быстрые хуки (~26-30 мс p50):** `python3 -S`, ленивые импорты по событиям и quote-aware парсер shell-сегментов без ложных срабатываний на `git commit -m` и `grep`.
- **Offline Quota Doctor (`python3 core/doctor.py . --sessions --redact`):** проверяет `.antigravityignore`, суммарный вес правил (workspace + `~/.gemini/config/` + установленные плагины), дубли имён правил, MCP-конфиги и реальные >240k транскрипты с процентом кэш-хитов и числом компакций.

Полная документация и FAQ находятся в [README.md](../README.md).
