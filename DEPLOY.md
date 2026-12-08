# Инструкция по деплою Warehouse Optimizer

> **Рекомендуемый способ:** Docker Compose (PostgreSQL + Redis + Celery + Gunicorn + Nginx).
> **Альтернатива:** Windows Server без Docker (Часть B ниже).
>
> **Актуальный коммит на GitHub:** `96ba865` (`Add HTTPS overlay (nginx-ssl/http + compose overlay, opt-in) and refresh deploy docs`). При деплое проверять `git log --oneline -1` и брать `master` не старше этого коммита.

---

## Часть A. Деплой через Docker Compose (рекомендуется)

### A1. Требования к серверу

| Параметр | Минимум |
|---|---|
| ОС | Linux (Ubuntu 20.04+ / Debian 11+) |
| Docker | 20.10+ |
| Docker Compose | 2.0+ |
| Порты | 80 (HTTP), 443 (HTTPS) |
| Диск | 10 ГБ (зависит от объёма данных) |
| RAM | 4 ГБ минимум (CP-SAT и прогноз едят память; 2 ГБ — только для пробы) |

### A2. Установка Docker

```bash
# Ubuntu / Debian
sudo apt update
sudo apt install -y docker.io docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker $USER
# Перелогиньтесь для применения группы docker
```

### A3. Клонирование проекта

```bash
git clone https://github.com/dmzlatin-oss/warehouse-optimizer.git /opt/warehouse_optimizer
cd /opt/warehouse_optimizer
git checkout master
```

> Репозиторий приватный: для `git clone/pull` нужен токен или SSH-ключ. Если GitHub на сервере недоступен — варианты без GitHub см. в `DEPLOY_STEPS.md` §3.1.1 (rsync / архив / готовый Docker-образ).

### A4. Настройка окружения

```bash
cp .env.example .env
```

Отредактируйте `.env`:

```ini
# Обязательные параметры
DJANGO_SECRET_KEY=<сгенерируйте-длинный-случайный-ключ>
DB_PASSWORD=<надёжный-пароль>
ALLOWED_HOSTS=<домен-или-ip-сервера>

# Для HTTP (без SSL)
SESSION_COOKIE_SECURE=0
CSRF_COOKIE_SECURE=0

# Для HTTPS (с SSL)
SESSION_COOKIE_SECURE=1
CSRF_COOKIE_SECURE=1
```

Генерация ключа:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"  # на Windows без Docker: python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())" — нужна уже установленная Django, поэтому на чистой машине надёжнее вариант с secrets
```

### A5. Подготовка данных

Файлы данных (xlsx, csv) **не копируются в образ** — они монтируются с хоста
как отдельная папка. Так их можно обновлять без пересборки контейнера.

```bash
mkdir -p /opt/warehouse_optimizer/Data
```

Скопируйте файлы данных в `/opt/warehouse_optimizer/Data`, сохранив структуру
подпапок, как в примерах команд импорта:

```
/opt/warehouse_optimizer/Data/
├── Warehauses.xlsx          # склады
├── ENS.xlsx                 # номенклатура
├── Sales/
│   └── Balt.xlsx            # продажи
└── Stock/
    └── Balt stock.xlsx      # остатки
```

### A5.1 Как связаны папка на хосте и папка в контейнере

В `docker-compose.yml` заданы две вещи, которые должны совпадать:

```yaml
volumes:
  - ./Data:/app/Data        # слева — папка на хосте, справа — путь в контейнере
environment:
  - DATA_DIR=/app/Data      # приложение читает файлы отсюда
```

Правила:

- **Левая часть** (`./Data`) — путь на сервере, относительно `docker-compose.yml`.
  Можно указать абсолютный: `/opt/warehouse_optimizer/Data:/app/Data`.
- **Правая часть** (`/app/Data`) — путь внутри контейнера. Он должен совпадать
  со значением `DATA_DIR`.
- **Папка на хосте должна существовать до запуска.** Если её нет, Docker создаст
  пустую папку от имени `root` — тогда импорт не найдёт файлы, а записать в неё
  из-под обычного пользователя не получится.
- **Права доступа.** Контейнер работает от пользователя `root` в этом образе,
  поэтому файлы должны быть доступны на чтение: `chmod -R 755 Data`.

### A5.2 Проверка, что папка видна внутри контейнера

После запуска:

```bash
# Список файлов, как их видит приложение
docker-compose exec web ls -la /app/Data

# Проверка, что DATA_DIR задан верно
docker-compose exec web python -c "from django.conf import settings; print(settings.DATA_DIR)"
```

Обе команды должны показать ваши файлы и `/app/Data` соответственно.

### A5.3 Обновление файлов данных

```bash
# Просто положите новый файл в папку на хосте — перезапуск не нужен
cp новый_файл.xlsx /opt/warehouse_optimizer/Data/Sales/Balt.xlsx

# Запустите импорт
docker-compose exec web python manage.py import_sales "Sales/Balt.xlsx" --warehouse-id 1
```

### A5.4 Windows-хост (Docker Desktop)

Если Docker Desktop работает на Windows, а файлы лежат на диске `E:`, путь
в `docker-compose.yml` пишется так:

```yaml
volumes:
  - E:/warehouse/Data:/app/Data
```

Нюансы Windows:

- Диск должен быть **разделён с Docker Desktop** (Settings → Resources → File Sharing).
- Права доступа (POSIX `chmod`) на NTFS не действуют — шаг `chmod` пропускается.
- Docker Desktop должен быть запущен: если `docker ps` отвечает ошибкой
  `cannot find the path specified`, запустите Docker Desktop и повторите.

### A5.5 База данных на локальной папке

Данные PostgreSQL тоже вынесены на хост — в папку `postgres_data/` рядом с
`docker-compose.yml`:

```yaml
db:
  volumes:
    - ./postgres_data:/var/lib/postgresql/data
```

Зачем: база лежит обычными файлами на диске сервера. Её видно в файловой
системе, легко скопировать целиком, а удаление контейнеров (`docker compose down`)
её не затрагивает.

Правила и нюансы:

- **Папка создаётся автоматически** при первом запуске, но её владельцем станет
  `root`. Если нужно заранее — создайте вручную и отдайте владельцу uid 999
  (пользователь `postgres` в образе):
  ```bash
  mkdir -p postgres_data
  sudo chown -R 999:999 postgres_data
  ```
- **Права обязательны.** PostgreSQL отказывается стартовать, если каталог данных
  доступен на запись посторонним. Если в логе `db` видно
  `data directory has invalid permissions` — выполните `chmod 700 postgres_data`.
- **Нельзя менять содержимое вручную.** Не редактируйте и не удаляйте файлы
  внутри — это внутренний формат PostgreSQL, а не набор таблиц.
- **Папка не попадает в git и в образ** — она исключена в `.gitignore` и
  `.dockerignore`.
- **Пустая папка ≠ пустая база.** Если папка существует, но пуста, PostgreSQL
  инициализирует базу заново. Если положить туда копию каталога с другого
  сервера — база поднимется с этими данными (версия PostgreSQL должна совпадать).

### A5.6 Бэкап и перенос базы

```bash
# Логический дамп (рекомендуется — переносится между версиями)
docker compose exec db pg_dump -U warehouse_user warehouse_optimizer > backup.sql

# Восстановление
cat backup.sql | docker compose exec -T db psql -U warehouse_user warehouse_optimizer
```

Физическая копия (для быстрого полного бэкапа, останавливая базу):

```bash
docker compose stop db
tar -czf postgres_data_$(date +%Y%m%d).tar.gz postgres_data/
docker compose start db
```

Копировать папку `postgres_data/` на работающей базе нельзя — получите
повреждённый слепок. Либо останавливайте `db`, либо используйте `pg_dump`.

### A6. Права доступа

```bash
chmod -R 755 /opt/warehouse_optimizer/Data
chmod 600 /opt/warehouse_optimizer/.env
```

### A7. Запуск

```bash
docker-compose up -d --build
```

### A8. Проверка статуса

```bash
docker-compose ps
```

Должны быть запущены:
- `db` — PostgreSQL
- `redis` — Redis
- `web` — Django + Gunicorn
- `celery` — Celery worker
- `celery-beat` — Celery beat
- `nginx` — веб-сервер (точка входа, порт 80)

### A9. Проверка логов

```bash
docker-compose logs -f web
docker-compose logs -f celery
```

### A10. Создание суперпользователя

```bash
docker-compose exec web python manage.py createsuperuser
```

### A11. Проверка работы

Откройте в браузере: `http://<IP-сервера>`

### A12. Импорт данных

Файлы данных лежат в примонтированной папке `Data/`. Путь можно указывать
абсолютным, относительным или только именем файла — в двух последних случаях
файл ищется в `DATA_DIR` (в контейнере это `/app/Data`).

```bash
# Импорт продаж
docker-compose exec web python manage.py import_sales "Sales/Balt.xlsx" --warehouse-id 1

# Импорт остатков
docker-compose exec web python manage.py import_stock "Stock/Balt stock.xlsx" --warehouse-id 1

# Импорт складов
docker-compose exec web python manage.py import_warehouses "Warehauses.xlsx"

# Импорт номенклатуры
docker-compose exec web python manage.py import_nomenclature "ENS.xlsx"
```

### A13. Обновление приложения

```bash
cd /opt/warehouse_optimizer
git pull
docker-compose down
docker-compose up -d --build
```

### A14. Резервное копирование

```bash
# Бэкап базы данных
docker-compose exec db pg_dump -U warehouse_user warehouse_optimizer > backup_$(date +%Y%m%d).sql

# Бэкап файлов данных
tar -czf data_backup_$(date +%Y%m%d).tar.gz /opt/warehouse_optimizer/Data/
```

### A15. Устранение неполадок

```bash
# Контейнер не запускается
docker-compose logs <service-name>

# Проблемы с правами доступа к данным
chmod -R 755 /opt/warehouse_optimizer/Data

# Сброс пароля администратора
docker-compose exec web python manage.py changepassword admin

# Перезапуск всех сервисов
docker-compose restart

# Остановка всех сервисов
docker-compose down
```

### A16. Мониторинг

```bash
# Проверка состояния контейнеров
docker-compose ps
docker stats

# Просмотр логов в реальном времени
docker-compose logs -f
```

### A17. HTTPS (Docker)

Проект уже содержит всю конфигурацию — серверу остаётся только сертификат и порт 443. По умолчанию стек работает по обычному HTTP (`nginx.conf`, порт 80), HTTPS выключен и ничего не ломает.

**Что уже лежит в проекте (правка только на сервере не требуется):**

- `nginx-ssl.conf` — TLS-сервер на 443 (TLS 1.2/1.3, `/static/`, `/media/`, проксирование в `web` с теми же таймаутами 900);
- `nginx-http.conf` — порт 80 становится редиректом на HTTPS (challenge letsencrypt через `/.well-known/acme-challenge/` остаётся доступен по HTTP);
- `docker-compose.https.yml` — overlay: публикует 443, монтирует `nginx-http.conf` вместо `nginx.conf`, добавляет `nginx-ssl.conf` в `conf.d/` и `./certs/` в контейнер;
- в `config/settings/production.py` — `SECURE_SSL_REDIRECT` / `SECURE_HSTS_*` включаются только переменными окружения, по умолчанию выключены.

**Что делает администратор сервера (шаг 1–4):**

1. Получить сертификат на доменное имя и положить в `./certs/`:
   - корпоративный ЦС: `fullchain.pem` + `privkey.pem` (ключ — `chmod 600`);
   - Let's Encrypt: выпустить через certbot (веб-ручник уже смонтирован в overlay как `./certbot/www`), результат скопировать в те же `./certs/`;
   - открыть входящий **443** в файрволе/облачной группе.
2. В `.env`:

   ```ini
   ALLOWED_HOSTS=<домен>,localhost,127.0.0.1
   CSRF_TRUSTED_ORIGINS=https://<домен>
   SESSION_COOKIE_SECURE=1
   CSRF_COOKIE_SECURE=1
   # по желанию после проверки входа:
   # SECURE_SSL_REDIRECT=1
   # SECURE_HSTS_SECONDS=31536000
   ```

3. Запустить стек с overlay (порт 443 поднимется, порт 80 начнёт редиректить):

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.https.yml up -d
   ```

4. Пересоздать nginx (bind-mount конфига обычным `restart` теряется):

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.https.yml up -d --force-recreate nginx
   curl -I http://<домен>    # ожидаемо: 301 на https://
   curl -I https://<домен>   # ожидаемо: 200/302, сертификат валиден
   ```

> ⚠️ `SESSION_COOKIE_SECURE=1` / `CSRF_COOKIE_SECURE=1` **без** настроенного TLS сломают вход: браузер перестанет отправлять cookie по HTTP. Порядок обратный вышеописанному не работает.
> Самоподписанный сертификат технически возможен (`openssl req -x509 ... -addext "subjectAltName=IP:<IP или DNS>"`), но браузер будет показывать предупреждение — это тест, а не production.

### A18. Безопасность

- Регулярно меняйте пароли в `.env` (`DB_PASSWORD`, `DJANGO_SECRET_KEY`)
- Для production включите HTTPS по разделу A17
- Публикуйте наружу только порты 80 и 443 (nginx); порты БД/Redis наружу не пробрасывайте

---

## Часть B. Деплой на Windows Server без Docker

> **Важно:** прод-зависимости ставятся из `requirements/base.txt`. В нём **нет `waitress`** — поэтому вариант ниже требует предварительно доустановить его отдельно (`pip install waitress`), либо запускать через gunicorn/whitenoise как в Docker. Без этой оговорки инструкция «Часть B» на чистом `base.txt` не заведётся.
> **Redis и Celery** — для фоновых расчётов (опционально, см. §9b).

---

## 1. Системные требования

| Параметр | Минимум |
|---|---|
| ОС | Windows Server 2019+ / Windows 10/11 |
| RAM | 4 ГБ |
| Диск | 20 ГБ (под БД + статика + логи + бэкапы) |
| Python | 3.11.x или новее (в Docker используется 3.12-slim) |
| Доступ | Администратор сервера |

---

## 2. Установка компонентов

### 2.1. Установка Python 3.11+

1. Скачайте Python 3.11+ (или 3.12) с [python.org](https://www.python.org/downloads/release/python-3119/)
2. При установке **обязательно** поставьте галочку **"Add Python to PATH"**
3. Проверка (PowerShell или CMD):
```powershell
python --version
# Python 3.11.x
```

### 2.2. Установка Git

1. Скачайте с [git-scm.com](https://git-scm.com/download/win)
2. Установите с настройками по умолчанию

### 2.3. (Опционально) Установка NSSM для автозапуска

1. Скачайте NSSM с [nssm.cc](https://nssm.cc/download)
2. Распакуйте и добавьте путь в `PATH` (например, `C:\Program Files\nssm\`)

---

## 3. Клонирование проекта

```powershell
# Создаём директорию проекта
mkdir C:\warehouse-optimizer
cd C:\warehouse-optimizer

# Клонируем репозиторий
git clone https://github.com/dmzlatin-oss/warehouse-optimizer.git .
```

> **Примечание:** если репозиторий приватный, используйте токен:
> `git clone https://<TOKEN>@github.com/dmzlatin-oss/warehouse-optimizer.git .`

---

## 4. Виртуальное окружение и зависимости

```powershell
cd C:\warehouse-optimizer

# Создаём venv
python -m venv venv

# Активируем
.\venv\Scripts\Activate.ps1

# Если ошибка политики выполнения, выполните от администратора:
# Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser

# Устанавливаем зависимости
pip install --upgrade pip
# requirements/base.txt, а НЕ requirements.txt: base.txt содержит только то,
# что нужно проекту (~22 пакета), а requirements.txt — это `pip freeze` всей
# машины разработки (170+ пакетов, включая посторонние инструменты). Установка
# full-списка на Windows занимает много времени и часто падает на пакетах,
# которым нужен компилятор.
pip install -r requirements/base.txt

# Проверка
python manage.py check --settings=config.settings.production
```

---

## 5. Настройка окружения

Создайте файл `.env` в корне проекта:

```powershell
notepad .env
```

Содержимое `.env`:

```ini
DJANGO_SECRET_KEY=сгенерируйте_случайный_ключ
DJANGO_SETTINGS_MODULE=config.settings.production
ALLOWED_HOSTS=localhost,127.0.0.1,IP_СЕРВЕРА
TIME_ZONE=Europe/Moscow

# Фоновые расчёты: оставьте 1 для одиночной работы,
# поставьте 0 после установки Redis (см. раздел 9b).
CELERY_TASK_ALWAYS_EAGER=1
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
```

> **Генерация ключа** (PowerShell):
> ```powershell
> python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
> ```

---

## 6. Миграции и статика

```powershell
cd C:\warehouse-optimizer
.\venv\Scripts\Activate.ps1

# Создаём файл БД
python manage.py migrate --settings=config.settings.production

# Собираем статику
python manage.py collectstatic --noinput --settings=config.settings.production
```

---

## 7. Создание суперпользователя

```powershell
cd C:\warehouse-optimizer
.\venv\Scripts\Activate.ps1
python manage.py createsuperuser --settings=config.settings.production
```

---

## 8. Загрузка данных

```powershell
cd C:\warehouse-optimizer
.\venv\Scripts\Activate.ps1

# Справочники
python manage.py import_warehouses --settings=config.settings.production
python manage.py import_nomenclature --settings=config.settings.production

# Транзакции
python manage.py import_sales --settings=config.settings.production
python manage.py import_stock --settings=config.settings.production

# (Опционально) Заполнение пропусков
python manage.py fill_stock_gaps --settings=config.settings.production
```

---

## 9. Запуск через Waitress (production WSGI)

### Проверка вручную

Создайте файл `run_server.py`:

```python
from waitress import serve  # требует: pip install waitress (в requirements/base.txt waitress нет)
from config.wsgi import application

if __name__ == '__main__':
    serve(application, host='0.0.0.0', port=8006, threads=4)
```

Запуск:

```powershell
cd C:\warehouse-optimizer
.\venv\Scripts\Activate.ps1
python run_server.py
```

Откройте `http://localhost:8006/` — должно работать.

### Автозапуск через Task Scheduler

1. Создайте файл `start_server.bat`:

```batch
@echo off
cd /d C:\warehouse-optimizer
call venv\Scripts\activate
python run_server.py
```

2. Откройте **Task Scheduler** (`taskschd.msc`)
3. **Create Task**:
   - **General**:
     - Name: `WarehouseOptimizer`
     - Run whether user is logged on or not
     - Run with highest privileges
   - **Triggers**:
     - At startup
   - **Actions**:
     - Start a program: `C:\warehouse-optimizer\start_server.bat`
   - **Settings**:
     - Allow task to be run on demand
     - If task fails, restart every 1 minute

### (Альтернатива) Автозапуск через NSSM

```powershell
nssm install WarehouseOptimizer
# Path: C:\warehouse-optimizer\venv\Scripts\python.exe
# Arguments: run_server.py
# Startup directory: C:\warehouse-optimizer
```

---

## 9b. Фоновые расчёты (Celery + Redis) — для многопользовательского режима

По умолчанию расчёт выполняется синхронно (в том же запросе). Для работы
2+ пользователей одновременно включите настоящего воркера Celery.

### Установите Redis (Windows)

```powershell
# Через winget
winget install Redis.Redis

# Или скачайте: https://github.com/memcached/redis-windows/releases
# Запуск без установки как сервиса:
.\redis-server.exe --port 6379
```

### Включите фоновый режим в `.env`

```ini
CELERY_TASK_ALWAYS_EAGER=0
CELERY_BROKER_URL=redis://127.0.0.1:6379/0
CELERY_RESULT_BACKEND=redis://127.0.0.1:6379/1
```

> **Обязательно поставьте `CELERY_TASK_ALWAYS_EAGER=0`.** Это самая частая
> ошибка: Redis стоит, брокер указан, но флаг остался `1` — тогда задача
> выполняется прямо в HTTP-запросе и многоминутный расчёт нормативов блокирует
> воркер gunicorn, а не уходит в фон. После установки Redis `manage.py check`
> сам выдаст предупреждение `celery.W001`, если флаг не переключён.

### Запустите воркер (отдельное окно)

```powershell
cd C:\warehouse-optimizer
.\venv\Scripts\Activate.ps1
celery -A config worker -l info --pool=solo
```

> `--pool=solo` обязателен на Windows ( multiprocessing pool там не поддерживается).

### Автозапуск воркера (Task Scheduler)

Создайте `start_worker.bat`:
```batch
@echo off
cd /d C:\warehouse-optimizer
call venv\Scripts\activate
celery -A config worker -l info --pool=solo
```
И добавьте в Task Scheduler: действие «Запустить программу» → `C:\warehouse-optimizer\start_worker.bat`,
триггер «При запуске», а также **перезапуск при сбое**.

### Как это работает

* При `CELERY_TASK_ALWAYS_EAGER=1` (по умолчанию) расчёт идёт в браузере: пользователь
  ждёт ~2 минуты, страница обновляется сама.
* При `CELERY_TASK_ALWAYS_EAGER=0` сервер мгновенно отвечает «в очереди» (HTTP 202),
  а считает воркер. Кнопка «Рассчитать нормативы» возвращает управление сразу.
* Если расчёт уже идёт (другой пользователь или воркер), сервер отвечает **409**,
  и интерфейс покажет «Расчёт по этой задаче уже выполняется».

### Проверка что воркер работает

```powershell
celery -A config inspect ping
celery -A config inspect active
```

---

## 9c. Переход на PostgreSQL (для 3+ пользователей одновременно)

SQLite держит одну пишущую транзакцию, поэтому при нескольких пользователях,
одновременно пишущих, возможна ошибка `database is locked`. PostgreSQL снимает
это ограничение. Приложение само выбирает движок: пока переменная `DATABASE_URL`
не задана, работает SQLite (ничего менять не нужно).

### 1. Установите PostgreSQL

```powershell
winget install PostgreSQL.PostgreSQL.18
```

Во время установки запомните пароль пользователя `postgres` и порт (по умолчанию 5432).

Проверьте, что служба работает:
```powershell
Get-Service postgresql-x64-18
```

### 2. Создайте базу и пользователя приложения

```powershell
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres -c "CREATE USER wh_user WITH PASSWORD 'SIPI_OBRAZTE_PASSWORD';"
& "C:\Program Files\PostgreSQL\18\bin\psql.exe" -U postgres -c "CREATE DATABASE warehouse_optimizer OWNER wh_user ENCODING 'UTF8';"
```

### 3. Задайте DATABASE_URL в `.env`

```ini
DATABASE_URL=postgres://wh_user:SIPI_OBRAZTE_PASSWORD@127.0.0.1:5432/warehouse_optimizer
DB_CONN_MAX_AGE=60
```

### 4. Примените миграции на новой базе

```powershell
cd C:\warehouse-optimizer
.\venv\Scripts\Activate.ps1
$env:DATABASE_URL="postgres://wh_user:SIPI_OBRAZTE_PASSWORD@127.0.0.1:5432/warehouse_optimizer"
python manage.py migrate --settings=config.settings.production
```

### 5. Перенесите данные

Перенос выполняется в два шага — сначала выгрузка из SQLite, затем загрузка в PostgreSQL:

```powershell
# Шаг 1: выгрузить из SQLite во временный файл
python manage.py transfer_data_to_postgres --dump --fixture C:\temp\wh_fixture.json

# Шаг 2: загрузить в PostgreSQL (DATABASE_URL должен быть задан!)
python manage.py transfer_data_to_postgres --load --fixture C:\temp\wh_fixture.json
```

> Fixture содержит все данные системы — храните её во временной папке и удалите
> после проверки переноса.

Скрипт исключает `django_session` (машинные cookie) и `django_migrations`
(их создаёт `migrate`), переносит первичные ключи как есть и **не удаляет**
уже существующие строки — повторный запуск безопасен.

### 5a. Что важно знать про перенос JSON-полей

Настройки колонок, фильтров и параметры задачи хранятся в JSON-полях. SQLite
складывает их как текст, PostgreSQL — как `jsonb`, поэтому при переносе значение
должно быть **декодировано один раз**, иначе получится «JSON-строка внутри JSON»
и приложение прочитает `params` как текст вместо словаря (задача падает с
`AttributeError: 'str' object has no attribute 'get'`).

Команда `transfer_data_to_postgres --load` уже делает это корректно. Если вы
переносили данные чем-то другим (например, `pgloader` или ручным SQL), проверьте:

```sql
SELECT jsonb_typeof(params) FROM assortment_assortmenttask;
```

Значение `string` вместо `object` — признак двойного кодирования. Исправляется
одной командой (снимает лишний слой):

```sql
UPDATE assortment_assortmenttask SET params = (params #>> '{}')::jsonb;
```

Такие поля есть у 24 колонок (настройки отображения, фильтры, параметры задач,
настройки системы), поэтому проверяйте их все, а не только `params`.

### 5a-2. Важно про даты и время (created_at / updated_at)

Команда `transfer_data_to_postgres --load` специально восстанавливает исходные
значения `created_at` / `updated_at` после вставки.

Это не косметика. Эти поля объявлены как `auto_now_add` / `auto_now`, поэтому
обычная вставка через ORM их **перезаписывает** текущим временем — и вся история
приложения (когда созданы задачи, настройки, когда вносились правки) была бы
потеряна. Команда делает дополнительный `UPDATE` с исходными значениями.

Если переносите данные чем-то другим и заметите, что все даты одинаковые и равны
дате переноса — это именно этот дефект. Восстановить:

```sql
-- пример для одной таблицы; значения берутся из исходной базы SQLite
UPDATE assortment_assortmenttask
SET created_at = '2026-08-09 17:06:18.081016',
    updated_at = '2026-08-16 15:04:00.629951'
WHERE id = 58;
```

Простое сравнение «SQLite против PostgreSQL» покажет расхождение в 3 часа
(Europe/Moscow), если значения интерпретировать по-разному — но Django читает
оба движка как UTC, поэтому переносить нужно наивное значение **как есть**,
без вычитания смещения.

### 5b. Ожидаемые расхождения после переноса (это нормально)

При первом пересчёте на PostgreSQL цифры могут слегка отличаться от SQLite.
Причина — не потеря данных, а два известных эффекта:

1. **Выбор модели при близком WAPE.** Если две модели дают почти одинаковый WAPE,
   побеждает та, которая чуть лучше отсортировалась. Разница в floating-point
   между движками может изменить победителя. На проверенных данных это затронуло
   **7 SKU из 3716**, причём числа (страховой запас, точка заказа, максимум)
   остались **идентичными** — изменилось только имя модели.

2. **Разница в третьем знаке** у единичных SKU из-за порядка вычислений.

Что важно: после этого приложение считает одинаково на обеих базах, и повторные
пересчёты на одной и той же базе дают одинаковый результат.

Если увидели расхождения — сверяйте по SKU и по числам, а не только по имени модели.

### 6. Проверьте перенос

```powershell
python manage.py shell -c "from apps.nomenclature.models import SKU; from apps.storage_standards.models import AssortmentStandard; print('SKU:', SKU.objects.count()); print('Нормативы:', AssortmentStandard.objects.count())"
```

Сравните с исходной базой SQLite:
```powershell
# в окне БЕЗ DATABASE_URL
python manage.py shell -c "from apps.nomenclature.models import SKU; from apps.storage_standards.models import AssortmentStandard; print('SKU:', SKU.objects.count()); print('Нормативы:', AssortmentStandard.objects.count())"
```

### 7. Создайте пользователя и проверьте расчёт

```powershell
python manage.py createsuperuser --settings=config.settings.production
```

Откройте приложение, запустите расчёт нормативов и сверьте цифры с SQLite.

### Как вернуться на SQLite

Уберите строку `DATABASE_URL` из `.env` и перезапустите сервис. Файл `db.sqlite3`
остаётся на месте и не изменяется при работе через PostgreSQL.


---

## 10. (Рекомендуется) IIS как reverse proxy

Если нужен доступ через стандартный порт 80/443:

1. Установите роли IIS + **URL Rewrite** + **Application Request Routing**
2. Создайте сайт, проксирующий на `http://127.0.0.1:8006/`

Или используйте **Nginx for Windows**:
```nginx
server {
    listen 80;
    server_name warehouse.local;

    location / {
        proxy_pass http://127.0.0.1:8006;
    }

    location /static/ {
        alias C:/warehouse-optimizer/staticfiles/;
    }
}
```

---

## 11. Обновление проекта

```powershell
cd C:\warehouse-optimizer
git pull origin master
.\venv\Scripts\Activate.ps1
pip install -r requirements/base.txt
python manage.py migrate --settings=config.settings.production
python manage.py collectstatic --noinput --settings=config.settings.production

# Перезапуск сервера
# Task Scheduler: перезапустите задачу
# Или перезапустите start_server.bat
```

---

## 12. Резервное копирование БД

```powershell
# Скрипт бэкапа (PowerShell)
$date = Get-Date -Format "yyyyMMdd"
$dest = "C:\Backups\db_$date.sqlite3"
Copy-Item "C:\warehouse-optimizer\db.sqlite3" $dest

# Восстановление
Copy-Item "C:\Backups\db_20260903.sqlite3" "C:\warehouse-optimizer\db.sqlite3"
```

Добавьте в Task Scheduler для автоматического бэкапа.

---

## 13. Устранение неполадок

| Проблема | Решение |
|---|---|
| `python is not recognized` | Переустановите Python с галочкой "Add to PATH" |
| `pip install` ошибки | `pip install --upgrade pip` |
| `Permission denied` | Запускайте от администратора |
| Порт занят | `netstat -ano \| findstr :8006` → убейте процесс |
| Статика не грузится | Проверьте `collectstatic` |
| 500 ошибки | Логи в консоли или в `C:\warehouse-optimizer\logs\` |

---

## 14. Структура папок после деплоя

```
C:\warehouse-optimizer\
├── venv\                 # Виртуальное окружение
├── db.sqlite3            # База данных
├── staticfiles\          # Собранная статика
├── media\                # Загруженные файлы
├── logs\                 # Логи (если настроены)
├── start_server.bat      # Скрипт запуска
├── run_server.py         # Waitress WSGI
├── .env                  # Переменные окружения
└── ...
```

---

## Контакты разработчика

При проблемах обращайтесь к разработчику проекта.
