# Развёртывание warehouse_optimizer на корпоративный сервер

> Инструкция для человека без нейросети: пошагово, только проверенные команды.
> Ниже перечислено то, что было выяснено экспериментально на реальном запуске,
> а не предположения.

<!-- СОДЕРЖАНИЕ -->

## 1. Что разворачиваем

Шесть контейнеров (docker-compose):

| Сервис | Образ | Назначение |
|---|---|---|
| `db` | postgres:16-alpine | База данных |
| `redis` | redis:7-alpine | Брокер очереди Celery |
| `web` | gunicorn ( Django ) | HTTP-приложение |
| `celery` | celery worker | Фоновые задачи |
| `celery-beat` | celery beat | Расписание автозагрузки |
| `nginx` | nginx:alpine | Единственная точка входа, порт 80 |

Внутренние порты `db` (5432) и `redis` (6379) **не публикуются** наружу — наружу
смотрит только nginx.

## 2. Требования к серверу

- Linux с установленным Docker Engine и Docker Compose v2
- Минимум 4 ГБ RAM (оптимизация CP-SAT ест много)
- ~2 ГБ свободного места под образы + место под `postgres_data/`
- Открытый входящий порт 80 (или 443 при HTTPS)

## 3. Порядок первого запуска

1. Получить код
2. Создать и заполнить `.env`
3. Подготовить папку данных
4. Собрать и запустить
5. Проверить, что всё живо
6. Создать администратора
7. Загрузить данные
8. Задать пути к данным
9. Проверить расчёт

Детали — по шагам ниже.

<!-- ШАГИ -->

### 3.1 Получить код

```bash
mkdir -p /opt/warehouse_optimizer
cd /opt/warehouse_optimizer
git clone https://github.com/dmzlatin-oss/warehouse-optimizer.git .
```

Проверка: `ls` должен показать `Dockerfile`, `docker-compose.yml`, `apps/`, `config/`.

### 3.2 Создать `.env`

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Заполнить обязательно:

| Переменная | Что писать |
|---|---|
| `DJANGO_SECRET_KEY` | сгенерировать: `python3 -c "import secrets; print(secrets.token_urlsafe(50))"` |
| `DB_PASSWORD` | длинный пароль |
| `DB_NAME`, `DB_USER` | по умолчанию годятся, но можно свои |
| `ALLOWED_HOSTS` | IP или домен сервера, через запятую |
| `CSRF_TRUSTED_ORIGINS` | **обязательно** со схемой: `http://<IP>`, `http://<домен>` |
| `SESSION_COOKIE_SECURE` | `0` для HTTP, `1` для HTTPS |
| `CSRF_COOKIE_SECURE` | `0` для HTTP, `1` для HTTPS |

Остальное (`EMAIL_*`) — необязательно.

> **Без `CSRF_TRUSTED_ORIGINS` Django 4.x отдаёт 403 на каждую форму**
> (включая вход). Это самая частая причина «сайт открывается, войти нельзя».

### 3.3 Подготовить папку данных

```bash
mkdir -p /opt/warehouse_optimizer/Data/Sales /opt/warehouse_optimizer/Data/Stock
```

Ожидаемая структура:

```
/opt/warehouse_optimizer/Data/
├── ENS.xlsx          # номенклатура
├── Warehauses.xlsx   # склады
├── Sales/
│   └── <файлы продаж>.xlsx
└── Stock/
    └── <файлы остатков>.xlsx
```

Правила:
- **Файлы продаж и остатков кладём в корень `Sales/` и `Stock/`**, не во вложенную
  `processed/`. После импорта они сами туда переедут.
- Файл с `~$` в начале имени (временная блокировка Excel) игнорируется.
- `Data/` **не должна попасть в git** — она в `.gitignore` и `.dockerignore`.

### 3.4 Собрать и запустить

```bash
cd /opt/warehouse_optimizer
docker compose build
docker compose up -d
```

Первая сборка долгая (~5–10 минут): ставится ortools, pandas, scipy, statsmodels.

### 3.5 Проверить, что всё живо

```bash
docker compose ps
```

Ожидаемо: **6 сервисов**, у `db` и `redis` статус `healthy`.

```bash
# миграции прошли без ошибок (последние строки лога)
docker compose logs web | tail -20

# приложение видит файлы данных
docker compose exec web ls -la /app/Data
docker compose exec web python -c "from django.conf import settings; print(settings.DATA_DIR)"
```

Вторая команда должна напечатать `/app/Data`, первая — показать твои файлы.

### 3.6 Создать администратора

```bash
docker compose exec web python manage.py createsuperuser
```

Ввести имя, email, пароль. Запомнить их — это единственный способ войти.

> Админка Django (`/admin/`) доступна **только суперпользователям**. Обычный
> сотрудник даже с флагом «staff» не попадёт.

### 3.7 Войти и проверить

Открыть в браузере `http://<IP-сервера>`. Должна открыться страница входа,
после входа — дашборд.

### 3.8 Загрузить данные

```bash
# Склады и номенклатура (файлы в корне Data/)
docker compose exec web python manage.py import_warehouses "Warehauses.xlsx"
docker compose exec web python manage.py import_nomenclature "ENS.xlsx"

# Продажи и остатки (после задания путей — см. 3.9)
docker compose exec web python manage.py import_sales "Sales/<файл>.xlsx"
docker compose exec web python manage.py import_stock "Stock/<файл>.xlsx"
```

Путь можно указывать **именем файла** или относительным путём — поиск идёт в
`DATA_DIR`. Абсолютный путь тоже работает.

Альтернатива: страница `/settings/` → кнопки «Загрузить сейчас».

### 3.9 Задать пути к продажам и остаткам

**Это важно: путей два разных механизма.**

| Источник | Где задаётся |
|---|---|
| Номенклатура, склады | `DATA_DIR` в `docker-compose.yml` (env), файлы в корне `Data/` |
| Продажи, остатки | в **базе**, через админку |

Через админку: `/admin/` → **Системные настройки** → «Добавить»:

| Поле | Продажи | Остатки |
|---|---|---|
| Параметр | `sales_data_path` | `stock_data_path` |
| Область | `global` | `global` |
| Значение | `"/app/Data/Sales"` | `"/app/Data/Stock"` |

> **Кавычки обязательны.** Поле `value` — это JSONField. Запись
> `"/app/Data/Sales"` (с кавычками) — верна. Запись `/app/Data/Sales` без кавычек
> Django отклонит как некорректный JSON.

### 3.10 Проверить расчёт

`/assortment/` → «Запуск оптимизации» → выбрать подразделение → запустить.

**Ожидание до ~10 минут.** Реальный замер на подразделении «Балт и СПб»:
**540 секунд**, 6549 SKU, coverage 95%. Страница висят всё это время — это нормально.

---

## 4. Таймауты — почему 900, а не 120

В `Dockerfile` gunicorn запускается с `--timeout 900`, а в `nginx.conf`
`proxy_connect/send/read_timeout` = `900s`.

Если уменьшить их (или кто-то «оптимизирует» назад до 120), получится так:

1. Расчёт идёт >120 секунд.
2. gunicorn убивает воркер: в логе `WORKER TIMEOUT`.
3. Задача **навсегда остаётся `running`** — код, ставящий `completed`, не доходит.
4. Кнопка «Пересчитать» отказывается её перезапускать (guard по статусу).

Починить застрявшую задачу можно только сменой статуса в БД:

```bash
docker compose exec web python manage.py shell -c "
from apps.assortment.models import AssortmentTask
print(AssortmentTask.objects.filter(status='running').update(status='failed'))
"
```

---

## 5. Чего делать НЕЛЬЗЯ

| ❌ | Почему |
|---|---|
| `docker compose down --remove-orphans` | Удаляет **все** контейнеры проекта, которых нет в этом compose-файле. Реальный случай: запуск из каталога `/home/dmitry` взял имя проекта `dmitry`, и команда снесла 9 контейнеров рабочего проекта |
| Запускать compose из чужого каталога | Имя проекта берётся из имени каталога → можно подмять чужой стек |
| `docker compose restart nginx` после правки `nginx.conf` | Bind-mount конфига теряется, контейнер падает (`no such file or directory`). Правильно: `docker compose up -d --force-recreate nginx` |
| Монтировать папку как `/mnt/e/...` (Windows) | В контейнере получается **пустая папка**. На Windows использовать `E:/путь` (прямые слэши) |
| Копировать `postgres_data/` на работающей базе | Получится повреждённый слепок. Только через `pg_dump` или со остановленной БД |
| Класть файлы продаж/остатков в `processed/` | Импорт туда специально не смотрит — это метка «уже обработано» |
| Редактировать `.env` на живом сервере без перезапуска | Настройки читаются при старте; правки не подхватятся |

---

## 6. Устранение неполадок

| Симптом | Причина | Что делать |
|---|---|---|
| `403 CSRF verification failed` при входе | Нет `CSRF_TRUSTED_ORIGINS` | Задать в `.env` со схемой, перезапустить `web` |
| `400 DisallowedHost` | IP/домена нет в `ALLOWED_HOSTS` | Добавить, перезапустить `web` |
| `502 Bad Gateway` | nginx стучится на старый IP `web` | `docker compose up -d --force-recreate nginx` |
| Страница открылась, админка недоступна | Вход не суперпользователем | Админка только для `is_superuser` |
| «Путь к данным ... не существует» | Не задан `SystemSetting` или папки нет | См. 3.9; создать папки на хосте |
| «Файлы *.xlsx не найдены» | Файлы в `processed/` или не в той папке | Переложить в корень `Sales/`/`Stock/` |
| Задача вечно `running` | Обрыв по таймауту | См. раздел 4 |
| `ImportError`/нет модулей в образе | Ставить зависимости из `requirements/base.txt`, а не из `requirements.txt` | `pip install -r requirements/base.txt` |
| Сборка падает на `collectstatic` | Сбой собирать нельзя, в Dockerfile нет `\|\| true` | Смотреть лог шага; причина реальная |

---

## 7. Обновление приложения

```bash
cd /opt/warehouse_optimizer
git pull
docker compose up -d --build
```

Миграции применяются автоматически при старте `web`. Если при обновлении менялся
`nginx.conf` — пересоздать nginx: `docker compose up -d --force-recreate nginx`.

---

## 8. Резервное копирование

```bash
# Бэкап базы
docker compose exec db pg_dump -U <DB_USER> <DB_NAME> > backup_$(date +%Y%m%d).sql

# Восстановление (-T обязателен, иначе ввод не дойдёт)
cat backup.sql | docker compose exec -T db psql -U <DB_USER> <DB_NAME>

# Бэкап файлов данных
tar -czf data_backup_$(date +%Y%m%d).tar.gz /opt/warehouse_optimizer/Data/
```

---

## 9. Автозагрузка

Celery beat работает по расписанию (UTC, время Москва = UTC+3):

| Источник | Время (Москва) |
|---|---|
| Продажи | 06:00 |
| Остатки | 07:00 |
| Номенклатура (ENS) | 06:30 |
| Склады (Warehauses) | 06:45 |

Кнопки ручного запуска: `/settings/` → «Загрузить сейчас» (все файлы из папки) и
«Автозагрузка (только новые)».

Расписание можно поменять в `/admin/` → django-celery-beat → Periodic tasks.

---

## 10. Проверено на реальном запуске

- 6 контейнеров поднялись, `db`/`redis` healthy
- 100 миграций применились на PostgreSQL 16
- 29 917 SKU, 199 складов, 242 298 продаж, 318 783 остатка загружены
- оптимизация «Балт и СПб»: **540 секунд**, status `completed`, coverage 95.0%
- все экраны отдают HTTP 200: `/`, `/assortment/`, `/assortment/<id>/`,
  `/assortment/<id>/api/`, `/storage-standards/`, `/warehouses/`, `/nomenclature/`,
  `/settings/`, `/exports/`, `/api/division/?division=...`
- реальный POST с CSRF-токеном авторизует администратора
- `docker build` проходит, `collectstatic` собирает 137 файлов



