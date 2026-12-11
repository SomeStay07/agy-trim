<p align="center">
  <img src="../assets/hero-banner.jpg" alt="agy-trim: компактные lifecycle-хуки для Antigravity и Gemini CLI" width="100%" />
</p>

# agy-trim

Компактные детерминированные lifecycle-хуки и offline-аудитор квоты для **Google Antigravity (`agy`)** и **Gemini CLI**.

[English](../README.md) | Русский

## Зачем

Markdown-правила в `AGENTS.md` или `CLAUDE.md` работают на первом ходе, а потом агент начинает их забывать. Тяжёлые харнессы с тысячами токенов инструкций только быстрее сжигают 5-часовую и недельную квоты.

`agy-trim` v0.6 оставляет только «золотое ядро» без лишнего обвеса:

- **~171 токен** постоянных правил (`0.9%` от лимита 20k правил Antigravity)
- **2 нужных скилла** (`trim-doctor` и `trim-handoff`)
- **0 внешних зависимостей** (только Python 3.9+ stdlib, без `npm` и `pip`)
- **0 сетевых запросов** (100% локально, атомарный state с `fcntl.flock`)
- **Только официальные Plugin и Extension API** (без account-switchers и патчей клиента)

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

## Что входит в золотое ядро (v0.6)

- **Контроль контекста и кэша (`PreInvocation` / `BeforeAgent`):** читает точные токены модели из `transcript.jsonl` (и Gemini `chats/*.json`), не ломает горячий кэш раньше времени и предупреждает около 180k и 235k токенов (плюс `.git/HEAD` drift без запуска subprocess `git`).
- **Evidence-gated `Stop`:** не даёт агенту завершить задачу после правок кода без прогона тестов/проверки (1 ретрай, поддержка монорепо, тишина на pure Q&A ходах, линтер не затирает упавший тест).
- **Защита честности тестов и маскированных пайпов:** переспрашивает при добавлении `.skip()` / `.only()` / `@pytest.mark.skip` / `#[ignore]` или удалении/комментировании ассертов при падающих тестах; отклоняет `pytest || true`, `pytest | tail` без `pipefail`, `pytest; echo ok`.
- **Circuit Breaker и защита сабагентов:** мгновенно останавливает повтор `exit 41`, 3 одинаковых или 6 чередующихся падений команд, циклы чтения/правок, рекурсию сабагентов и fan-out >3 за ход (включая `swarm`).
- **Щит от lock-файлов и базовые guardrails:** блокирует полное чтение `package-lock.json`/`pnpm-lock.yaml`/`*.min.js`, опасные `rm -rf /`, `git push --force`/`+main`, `git reset --hard`, `DROP TABLE`, чтение `.env`/ключей (включая симлинки) без ложных срабатываний на `git commit -m`, `grep`, `cp .env.example .env` и `--dry-run`.
- **Offline Quota Doctor (`python3 core/doctor.py . --sessions --redact`):** аудит `.antigravityignore`, суммарного веса правил, дублей, MCP-конфигов (включая битый JSON) и тяжёлых >240k транскриптов.

Полная документация и настройки находятся в [README.md](../README.md).
