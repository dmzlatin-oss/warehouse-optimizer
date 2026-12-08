# Задание: развернуть сервер для системы «Оптимизация складов»

## Что нужно сделать

Развернуть веб-приложение (Django) на сервере с помощью Docker Compose.
Проект уже подготовлен к запуску: есть `Dockerfile`, `docker-compose.yml`,
`nginx.conf`, `.env.example` и подробная инструкция `DEPLOY.md` в корне репозитория.

**Полная пошаговая инструкция — в файле `DEPLOY.md`, раздел «Часть A».** Ниже — суть и критерии приёмки.

---

## Что нужно от вас перед началом

Уточните у заказчика и получите:

1. **Доступ к репозиторию** — `https://github.com/dmzlatin-oss/warehouse-optimizer.git`
   (репозиторий приватный, нужен токен или SSH-ключ).
2. **IP-адрес или домен сервера** — потребуется в настройках.
3. **Файлы данных** (скопировать в папку `Data/`, структура ниже):
   - `Warehauses.xlsx` — справочник складов
   - `ENS.xlsx` — номенклатура
   - `Sales/…` — продажи (по файлу на склад)
   - `Stock/…` — остатки (по файлу на склад)

---

## Требования к серверу

| Параметр | Значение |
|---|---|
| ОС | Linux (Ubuntu 20.04+ / Debian 11+) |
| Docker | 20.10+ |
| Docker Compose | v2 (`docker compose`, не `docker-compose`) |
| RAM | 2 ГБ минимум |
| Диск | 10 ГБ минимум |
| Открытый порт | **80** (входящий) |

---

## Порядок работ

### 1. Установить Docker

```bash
sudo apt update
sudo apt install -y docker.io docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
# Перелогиниться, чтобы применилась группа docker
```

### 2. Получить код

```bash
git clone https://github.com/dmzlatin-oss/warehouse-optimizer.git /opt/warehouse_optimizer
cd /opt/warehouse_optimizer
git checkout master
```

Проверить, что текущий коммит — `86f3800` или новее (feat: order-based safety stock on head contour, creator tracking and UI fixes):

```bash
git log --oneline -1
```

### 3. Настроить окружение

```bash
cp .env.example .env
nano .env
```

Заполнить **обязательные** параметры:

```ini
# Сгенерировать: python3 -c "import secrets; print(secrets.token_urlsafe(50))"
DJANGO_SECRET_KEY=<длинный случайный ключ>

# Надёжный пароль для базы данных
DB_PASSWORD=<пароль>

# IP или домен сервера
ALLOWED_HOSTS=192.168.1.10

# То же, но с указанием схемы — обязательно для входа в систему
CSRF_TRUSTED_ORIGINS=http://192.168.1.10
```

Оставить как есть (развёртывание по HTTP, без SSL):

```ini
SESSION_COOKIE_SECURE=0
CSRF_COOKIE_SECURE=0
```

> Если позже будет настроен HTTPS — поменять оба значения на `1` и указать
> `CSRF_TRUSTED_ORIGINS=https://ваш-домен`.

Ограничить права на файл с паролями:

```bash
chmod 600 .env
```

### 4. Разложить файлы данных

```bash
mkdir -p Data/Sales Data/Stock
```

Скопировать файлы так, чтобы получилось:

```
/opt/warehouse_optimizer/Data/
├── Warehauses.xlsx
├── ENS.xlsx
├── Sales/
│   └── <файлы продаж>.xlsx
└── Stock/
    └── <файлы остатков>.xlsx
```

Папка монтируется в контейнер как `/app/Data` — файлы можно обновлять
без пересборки образа.

### 5. Запустить

```bash
docker compose up -d --build
```

Первая сборка занимает несколько минут.

### 6. Проверить, что все сервисы поднялись

```bash
docker compose ps
```

Должны быть запущены **шесть** сервисов со статусом `running` (у `db` и `redis` — `healthy`):

| Сервис | Назначение |
|---|---|
| `db` | PostgreSQL |
| `redis` | Redis (очередь задач) |
| `web` | Django + Gunicorn |
| `celery` | Обработчик фоновых расчётов |
| `celery-beat` | Планировщик задач |
| `nginx` | Веб-сервер, точка входа на порту 80 |

Посмотреть логи, если что-то не поднялось:

```bash
docker compose logs -f web
docker compose logs -f db
```

### 7. Создать администратора

```bash
docker compose exec web python manage.py createsuperuser
```

### 8. Загрузить данные

Порядок важен — сначала справочники, потом транзакции:

```bash
# Склады
docker compose exec web python manage.py import_warehouses "Warehauses.xlsx"

# Номенклатура
docker compose exec web python manage.py import_nomenclature "ENS.xlsx"

# Продажи (имя файла и ID склада — уточнить у заказчика)
docker compose exec web python manage.py import_sales "Sales/<файл>.xlsx" --warehouse-id 1

# Остатки
docker compose exec web python manage.py import_stock "Stock/<файл>.xlsx" --warehouse-id 1
```

Список ID складов, если понадобится:

```bash
docker compose exec web python manage.py shell -c "from apps.warehouses.models import Warehouse; [print(w.id, w.name) for w in Warehouse.objects.all()]"
```

### 9. Проверить работу приложения

Открыть в браузере: `http://<IP-сервера>`

Войти под созданным администратором.

---

## Критерии приёмки

Задание считается выполненным, когда:

1. `docker compose ps` показывает **6 запущенных сервисов** (`db` и `redis` — `healthy`).
2. Приложение открывается по `http://<IP-сервера>` **без указания порта** (через nginx, порт 80).
3. Вход в систему работает — форма логина принимает пароль и пускает в интерфейс.
   (Если вход даёт ошибку «CSRF verification failed» — неверно заполнен `CSRF_TRUSTED_ORIGINS`.)
4. Данные загружены: разделы «Склады» и «Номенклатура» не пустые.
5. Запускается расчёт: создаётся задача оптимизации, расчёт доходит до статуса «завершён».
6. Перезагрузка сервера (`sudo reboot`) не ломает систему:
   ```bash
   # после перезагрузки
   cd /opt/warehouse_optimizer && docker compose up -d
   ```
   Данные на месте — база лежит в папке `postgres_data/`, файлы данных в `Data/`.
   Все шесть сервисов поднимаются без ручного вмешательства
   (в конфигурации задан `restart: unless-stopped`).

7. Данные сохраняются при перезапуске контейнеров:
   ```bash
   docker compose restart
   # после перезапуска данные должны остаться на месте
   ```

---

## Проверено на тестовом запуске

Конфигурация была проверена реальным запуском стека. Работает:
миграции применяются автоматически, вход в систему через nginx на порту 80,
файлы данных видны внутри контейнера, импорт по имени файла находит файл,
Celery отвечает на `ping`, данные переживают перезапуск.

Если что-то из этого не работает на вашем сервере — присылайте вывод
`docker compose logs` соответствующего сервиса.

---

## Что прислать в отчёте

1. Адрес, по которому открывается система.
2. Вывод `docker compose ps`.
3. Версию коммита: `git log --oneline -1`.
4. Логин администратора (пароль — **не присылать в переписке**).
5. Скриншот главной страницы и раздела «Номенклатура» с данными.

---

## Автоматическая загрузка данных (production, Docker)

Celery Beat уже настроен в `docker-compose.yml` и расписаниях `config/celery.py`.
При старте сервера в БД создаются задачи:

| Задача | Время | Команда |
|--------|-------|---------|
| `core.import_new_sales` | 03:00 | `import_new_sales` |
| `core.import_new_stock` | 04:00 | `import_new_stock` |

### Как изменить время загрузки

1. Зайти в Django admin: `/admin/`
2. Раздел **Periodic tasks** (`django_celery_beat` → `Periodic tasks`)
3. Выбрать задачу (`core.import_new_sales` или `core.import_new_stock`)
4. Изменить crontab (минута/час) и сохранить

### Как проверить, что задачи отработали

```bash
docker compose logs celery | grep -E "import_new_sales|import_new_stock"
docker compose logs celery-beat
```

В БД: раздел **Periodic tasks** — у каждой задачи есть поле `Last run`.

---

## Автоматическая загрузка данных (Windows dev-сервер)

Для dev-сервера на Windows (без Docker) автоматическая загрузка настраивается через **Windows Task Scheduler**. В production (Docker) это делает Celery Beat — см. раздел выше.

### Что делает авто-загрузка

- Сканирует `Data/Sales/` и `Data/Stock/` на наличие новых `.xlsx` файлов (пропускает `~$` временные)
- Определяет склад и диапазон дат в каждом файле
- Удаляет старые данные по складу за этот диапазон, загружает новые
- Перемещает обработанные файлы в `processed/`
- Защита от двойного запуска: lock-файл

### Настройка расписания

1. Открыть **Планировщик заданий Windows** (`taskschd.msc`)

2. Создать задачу: **«Загрузка продаж warehouse»**
   - **Тригigger:** ежедневно, например в 03:00
   - **Действие:** запуск программы
   - **Программа:** `cmd.exe`
   - **Аргументы:**
     ```
     /c "cd /d E:\Docker_files\docs\Warehouse optimization (mimo)\warehouse_optimizer && venv\Scripts\python.exe manage.py import_new_sales >> logs\import_sales.log 2>&1"
     ```

3. Создать задачу: **«Загрузка остатков warehouse»**
   - То же, но команда:
     ```
     /c "cd /d E:\Docker_files\docs\Warehouse optimization (mimo)\warehouse_optimizer && venv\Scripts\python.exe manage.py import_new_stock >> logs\import_stock.log 2>&1"
   ```
   - Время: 04:00 (после продаж)

4. В свойствах задачи установить:
   - «Выполнять независимо от того, вошёл пользователь в систему или нет»
   - «Запускать с наивысшими правами»

### Ручной запуск (проверка)

```
cd E:\Docker_files\docs\Warehouse optimization (mimo)\warehouse_optimizer
venv\Scripts\python.exe manage.py import_new_sales
venv\Scripts\python.exe manage.py import_new_stock
```

Или через интерфейс: страница «Настройки» → кнопки «Автозагрузка продаж» / «Автозагрузка остатков».

---

## Важные замечания

- **Папка `Data/` и `postgres_data/` лежат на хосте**, а не внутри контейнера.
  Данные не теряются при пересоздании контейнеров. Удаление контейнеров
  (`docker compose down`) данные **не** удаляет.
- **Порты 5432 (БД) и 6379 (Redis) наружу не открыты** — это сделано намеренно.
  Не публиковать их без необходимости.
- **Перед обновлением кода делать бэкап базы**:
  ```bash
  docker compose exec db pg_dump -U warehouse_user warehouse_optimizer > backup_$(date +%Y%m%d).sql
  ```
- **Права на папку с базой.** Если `db` не стартует с ошибкой
  `data directory has invalid permissions`, выполнить:
  ```bash
  sudo chmod 700 postgres_data
  ```
- **Не редактировать файлы внутри `postgres_data/`** — это внутренний формат
  PostgreSQL, а не набор таблиц.
- **Обновление приложения**:
  ```bash
  cd /opt/warehouse_optimizer
  git pull
  docker compose down
  docker compose up -d --build
  ```

---

## Если что-то не работает

| Симптом | Что проверить |
|---|---|
| `docker: command not found` | Docker не установлен или не перелогинились после `usermod` |
| Порт 80 занят | `sudo ss -tlnp \| grep :80` — остановить конфликтующий сервис |
| Страница не открывается | `docker compose logs nginx web` |
| «CSRF verification failed» при входе | `CSRF_TRUSTED_ORIGINS` в `.env` — должен содержать `http://<IP>` |
| `db` не стартует | `docker compose logs db`; чаще всего права на `postgres_data/` |
| Импорт: «File not found» | Файл лежит не в `Data/` или неверный путь внутри команды |
| 500 при работе | `docker compose logs web` — там настоящая ошибка |

Полная инструкция с дополнительными разделами (Windows-хост, переход с SQLite,
резервное копирование) — в файле `DEPLOY.md`.
