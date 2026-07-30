# Security Checklist — Trading AI Assistant

## Результаты аудита (Этап 0)

### 1. Git History — Secrets Leakage

| Проверка | Статус |
|----------|--------|
| `.env` когда-либо коммитился? | ✅ Нет — `git log --all --full-history -- .env` пуст |
| `OPENROUTER_API_KEY` в диффах? | ✅ Нет — только `.env.example` с placeholder'ами |
| `TELEGRAM_BOT_TOKEN` в диффах? | ✅ Нет — только `.env.example` с placeholder'ами |
| `JWT_SECRET` в диффах? | ✅ Нет — не используется в проекте |

**Вывод:** Живые ключи **никогда не попадали** в историю git. Очистка истории не требуется.

### 2. .gitignore — проверка исключений

| Паттерн | Статус | Комментарий |
|---------|--------|-------------|
| `.env` | ✅ | Исключён |
| `trading_ai.db` | ✅ | Исключён |
| `trading_ai.db-wal` | ✅ | Исключён |
| `trading_ai.db-shm` | ✅ | Исключён |
| `__pycache__/` | ✅ | Исключён |
| `logs/` | ✅ | Исключён |
| `*.db` (wildcard) | ⚠️ | Нет wildcard — `test_trade_journal.db` **уже в git** |
| `*.db-wal` / `*.db-shm` | ⚠️ | Нет wildcard |
| `data/screenshots/` | ⚠️ | **Не исключён** — 2 JPG уже в git |
| `et --hard 9768250` | ⚠️ | Случайный файл в git |

**Рекомендация:** Добавить в `.gitignore`:
```
*.db
*.db-wal
*.db-shm
data/screenshots/
et --hard 9768250
```
Затем удалить из git-индекса:
```bash
git rm --cached test_trade_journal.db test_trade_journal.db-wal test_trade_journal.db-shm
git rm --cached data/screenshots/*.jpg
git rm --cached "et --hard 9768250"
git commit -m "chore: remove tracked db/screenshots/stray files, add to .gitignore"
```

### 3. POST /run-now — защита ADMIN_API_KEY

| Проверка | Статус |
|----------|--------|
| Эндпоинт проверяет `X-API-Key`? | ✅ Да (`_require_admin_key` в `app/main.py:78-82`) |
| Если `ADMIN_API_KEY` пуст — пропускает? | ✅ Да (строка 79-80: `if not settings.ADMIN_API_KEY: return`) |
| Warning в логах при пустом ключе? | ✅ Да (lifespan, строки 147-151) |
| Warning в README? | ⚠️ **Нет** — нужно добавить |

**Вывод:** Логика защиты корректна. Но нет явного предупреждения в README.md.

---

## Чек-лист: перед выкладкой сервера в интернет

### 🔴 Критично (сделать обязательно)

- [ ] **Сменить TELEGRAM_BOT_TOKEN** — через @BotFather → /revoke → получить новый
- [ ] **Пересоздать OpenRouter API key** — зайти на https://openrouter.ai/keys → создать новый → обновить `.env`
- [ ] **Задать ADMIN_API_KEY** — сгенерировать случайную строку (например, `openssl rand -hex 32`) и добавить в `.env`:
      ```
      ADMIN_API_KEY=<случайная_строка>
      ```
- [ ] **Проверить, не забыт ли `.env` в git** — `git log --all --full-history -- .env`
- [ ] **Убедиться, что сервер слушает НЕ `0.0.0.0`** (или стоит reverse-proxy с авторизацией):
      - Для продакшена: `uvicorn app.main:app --host 127.0.0.1 --port 8000` + nginx/caddy
      - Для локальной разработки: `--host 0.0.0.0` допустимо, но только если нет внешнего доступа

### 🟡 Важно (рекомендуется)

- [ ] **Добавить `*.db*` в `.gitignore`** — чтобы тестовые БД случайно не попали в репозиторий
- [ ] **Добавить `data/screenshots/` в `.gitignore`** — скриншоты могут содержать чувствительную информацию
- [ ] **Удалить из git-индекса** уже попавшие файлы:
      ```bash
      git rm --cached test_trade_journal.db test_trade_journal.db-wal test_trade_journal.db-shm
      git rm --cached data/screenshots/*.jpg
      git rm --cached "et --hard 9768250"
      git commit -m "chore: remove tracked db/screenshots/stray files"
      ```
- [ ] **Удалить случайный файл** `et --hard 9768250` (создан ошибочной командой git)
- [ ] **Добавить предупреждение в README.md** про обязательность `ADMIN_API_KEY` на публичном сервере
- [ ] **Настроить HTTPS** (через reverse-proxy: nginx + Let's Encrypt / Caddy)
- [ ] **Ограничить доступ по IP** (firewall / nginx allow/deny), если сервер непубличный
- [ ] **Настроить регулярную ротацию логов** — логи могут содержать чувствительные данные
- [ ] **Включить `OUTCOME_TRACKING_ENABLED=true`** (уже по умолчанию) — но проверить, что таблица `outcome` не содержит PII

### 🟢 Дополнительно (хорошо бы)

- [ ] **Проверить зависимости на известные уязвимости**:
      ```bash
      pip-audit
      ```
- [ ] **Настроить rate limiting** на FastAPI (медленный брутфорс `X-API-Key`)
- [ ] **Добавить healthcheck** — эндпоинт `/health` без авторизации (уже есть `/`)
- [ ] **Настроить автоматическое обновление** `.env` при смене ключей (напоминалка в календарь раз в 3 месяца)
- [ ] **Проверить, что `TELEGRAM_ALLOWED_CHAT_IDS` настроен** — если бот непубличный, доступ должен быть только у конкретных chat_id

---

## План действий после проверки (вручную)

1. @BotFather → `/revoke` → новый TELEGRAM_BOT_TOKEN → в `.env`
2. https://openrouter.ai/keys → пересоздать API key → в `.env`
3. Сгенерировать ADMIN_API_KEY → в `.env`
4. Выполнить `git rm --cached` для файлов из чек-листа выше
5. Добавить `*.db*`, `data/screenshots/` в `.gitignore`
6. Закоммитить изменения