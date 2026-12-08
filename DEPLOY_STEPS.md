# Деплой warehouse_optimizer: пошаговая инструкция для новичка

> **Кому этот файл.** Человеку, который делает деплой первый раз.
> **Что внутри.** Полная последовательность действий: где нажать, что ввести,
> что должно получиться. Без предположений, что ты «и так знаешь».
>
> Проект: `warehouse_optimizer` (система оптимизации складов).
> Итог: работающее приложение в Docker на Linux-сервере.

---

## Как читать этот документ

- **Жирным** выделено то, что ты вводишь или видишь на экране.
- Блоки ```bash — команды для терминала (их надо вводить построчно).
- Значок ⏱ — где нужно подождать.
- Значок ✅ — где сверить результат.
- Значок ⚠️ — место, где чаще всего ошибаются.

В конце каждого шага есть строка **«Проверка»** — её надо выполнить, прежде чем
идти дальше. Если проверка не прошла — ищи свою проблему в разделе
«11. Если что-то не работает».

---

## Содержание

1. [Что мы разворачиваем](#1)
2. [Подготовка: что установить](#2)
3. [Шаг 1. Скачать код](#3)
4. [Шаг 2. Настроить `.env`](#4)
5. [Шаг 3. Положить данные](#5)
6. [Шаг 4. Собрать и запустить](#6)
7. [Шаг 5. Проверить, что всё живо](#7)
8. [Шаг 6. Создать администратора](#8)
9. [Шаг 7. Войти](#9)
10. [Шаг 8. Загрузить данные](#10)
11. [Шаг 9. Запустить расчёт](#11)
12. [Шаг 10. Включить HTTPS (по желанию)](#https)
13. [Чего делать нельзя](#12)
13. [Обновление и бэкап](#13)
14. [Если что-то не работает](#14)

---

<a id="1"></a>
## 1. Что мы разворачиваем

Приложение работает в **контейнерах** — это изолированные «коробки» с программой
внутри. Их шесть:

| Контейнер | Что это | Зачем |
|---|---|---|
| `db` | PostgreSQL | Хранит все данные |
| `redis` | Redis | Очередь для фоновых задач |
| `web` | gunicorn + Django | Само приложение |
| `celery` | Celery worker | Выполняет фоновые задачи |
| `celery-beat` | Celery beat | Запускает задачи по расписанию |
| `nginx` | nginx | «Входная дверь»: единственный порт наружу |

Все они описаны в файле **`docker-compose.yml`** в корне проекта. Тебе не нужно
ничего в нём править, если ты следуешь инструкции.

**Понадобится:** Linux-сервер, Docker, терминал, браузер.

---

<a id="2"></a>
## 2. Подготовка: что установить

### 2.1 Проверь, что Docker установлен

Открой терминал на сервере и введи:

```bash
docker --version
docker compose version
```

✅ Должно быть что-то вроде:
```
Docker version 24.x.x
Docker Compose version v2.x.x
```

⚠️ Если команды нет — Docker не установлен. Поставь по официальной инструкции:
<https://docs.docker.com/engine/install/> (Ubuntu/Debian) и
<https://docs.docker.com/compose/install/linux/> для Compose.

### 2.2 Проверь место и память

```bash
free -h          # память
df -h /          # место на диске
```

✅ Нужно: **минимум 4 ГБ RAM**, около **2 ГБ** свободного места (образы).

### 2.3 Узнай IP-адрес сервера

```bash
hostname -I
```

✅ Запиши его куда-нибудь. Пригодится в шаге 2 — это адрес, по которому ты будешь
открывать сайт.

<!-- ЧАСТЬ2 -->

---

<a id="3"></a>
## 3. Шаг 1. Скачать код

**Где:** терминал на сервере.

```bash
sudo mkdir -p /opt/warehouse_optimizer
cd /opt/warehouse_optimizer
```

Скачиваем код из GitHub:

```bash
git clone https://github.com/dmzlatin-oss/warehouse-optimizer.git .
```

> ⚠️ **Если репозиторий приватный**, `git clone` спросит логин и пароль. У GitHub
> вместо пароля нужен **токен**: GitHub → Settings → Developer settings →
> Personal access tokens → Generate new token (отметить `repo`). Токен — это и
> есть «пароль».

✅ **Проверка:**
```bash
ls
```
Должны быть видны: `Dockerfile`, `docker-compose.yml`, `docker-compose.https.yml`
(HTTPS-overlay), `nginx.conf`, `nginx-ssl.conf`, `nginx-http.conf`, `apps`,
`config`, `requirements`, `DEPLOY.md`, `DEPLOY_STEPS.md`.

### 3.1.1 Если GitHub недоступен

На корпоративном сервере доступ к интернету или к GitHub может быть закрыт.
Тогда код завозится **файлами**. Меняется только этот шаг — всё остальное
инструкции остаётся прежним.

**Вариант A. Скопировать папку по сети (`rsync`)**

Если есть доступ к машине, где лежит проект:

```bash
mkdir -p /opt/warehouse_optimizer
rsync -av --progress \
      --exclude venv --exclude .git --exclude Data \
      --exclude staticfiles --exclude media --exclude postgres_data \
      user@<машина-источник>:/opt/warehouse_optimizer/ \
      /opt/warehouse_optimizer/
```

**Вариант B. Перенести архивом**

```bash
# 1) На машине-источнике собрать архив:
tar --exclude=venv --exclude=.git --exclude=Data \
    --exclude=staticfiles --exclude=media --exclude=postgres_data \
    -czf /tmp/wo.tar.gz -C /opt warehouse_optimizer

# 2) Перенести /tmp/wo.tar.gz на сервер (флешка, внутренний портал, scp).
# 3) На сервере распаковать:
mkdir -p /opt
tar -xzf wo.tar.gz -C /opt
```

**Вариант C. Только Docker-образ** (если нельзя завозить даже файлы)

```bash
# На машине-источнике:
docker save warehouse_optimizer-web:latest | gzip > /tmp/wo-image.tar.gz

# На сервере:
gunzip -c /tmp/wo-image.tar.gz | docker load
```

При этом в `docker-compose.yml` заменить у сервисов `build: .` на
`image: warehouse_optimizer-web:latest`.

#### Что НЕ переносить между машинами

| Папка | Почему |
|---|---|
| `venv/` | Внутри бинарные модули под конкретный Python и ОС. В Docker он вообще не используется |
| `Data/` | У каждого сервера свои данные (шаг 3) |
| `.env` | Секреты привязаны к машине; создаётся заново (шаг 2) |
| `staticfiles/`, `media/` | Генерируются при сборке образа |
| `postgres_data/` | Локальная база, не переносится |
| `.git` | Нужен только для `git pull`; без GitHub не нужен |

✅ **Проверка** (та же, что и выше): `ls` должен показать `Dockerfile`,
`docker-compose.yml`, `apps`, `config`.

> **Про обновления.** При деплое через GitHub обновление — это `git pull`.
> Без GitHub каждое обновление — повтор этого шага: заново собрать архив на
> источнике и перенести. Если в компании есть внутренний GitLab, лучше
> использовать его: тогда `git clone` работает так же, только с внутренним
> адресом.

---

<a id="4"></a>
## 4. Шаг 2. Настроить `.env`

Приложению нужны **секреты и адреса**. Они хранятся в файле `.env`. В репозитории
лежит только шаблон `.env.example` — его надо скопировать и заполнить.

**Где:** терминал, та же папка `/opt/warehouse_optimizer`.

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Откроется текстовый редактор `nano`. Правь значения, затем:
- **`Ctrl+O`**, Enter — сохранить;
- **`Ctrl+X`** — выйти.

### Что обязательно заполнить

| Строка | Что написать |
|---|---|
| `DJANGO_SECRET_KEY=` | случайная строка (см. генератор ниже) |
| `DB_PASSWORD=` | любой длинный пароль |
| `ALLOWED_HOSTS=` | IP-адрес сервера из шага 2.3. Если будет домен — см. шаг 10 (HTTPS): вписать домен |
| `CSRF_TRUSTED_ORIGINS=` | `http://<IP-адрес>`. Для HTTPS: `https://<домен>` |
| `SESSION_COOKIE_SECURE=0` | оставить `0` (HTTP) |
| `CSRF_COOKIE_SECURE=0` | оставить `0` (HTTP) |

### Сгенерировать секретный ключ

Открой **отдельную** вкладку терминала и выполни:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(50))"
```

Скопируй полученную строку и вставь после `DJANGO_SECRET_KEY=`.

Если `python3` нет:
```bash
openssl rand -base64 48
```

Пример готового файла:

```ini
DJANGO_SECRET_KEY=JluxoabnukzbcVejLLGUBJtSeIhW0BwoNv0inKSQSUZhsSIlteFtZg1314s7sMmd9Eg
DB_NAME=warehouse_optimizer
DB_USER=warehouse_user
DB_PASSWORD=мой-сложный-пароль
ALLOWED_HOSTS=10.20.30.40
CSRF_TRUSTED_ORIGINS=http://10.20.30.40
SESSION_COOKIE_SECURE=0
CSRF_COOKIE_SECURE=0
```

⚠️ **Про `CSRF_TRUSTED_ORIGINS`:** если его не заполнить, Django отдаёт ошибку
`403 CSRF verification failed` на **каждой** форме — включая вход. Симптом:
«сайт открывается, но войти нельзя». Значение должно быть **со схемой**:
`http://...`, а не просто IP.

⚠️ После правки `.env` приложение перечитывает его **только при перезапуске**.

✅ **Проверка:** файл существует и права 600.
```bash
ls -la .env
```
Должно быть `-rw-------`.

---

<a id="5"></a>
## 5. Шаг 3. Положить данные

Приложение читает Excel-файлы из папки **`Data/`** рядом с `docker-compose.yml`.
Она подключается как общая папка, поэтому её можно обновлять без пересборки.

**Где:** терминал.

```bash
mkdir -p Data/Sales Data/Stock
```

Теперь зайди в эту папку **через проводник** (или `scp`, если файлы на другой машине)
и разложи файлы так:

```
/opt/warehouse_optimizer/Data/
├── ENS.xlsx            ← номенклатура (справочник товаров)
├── Warehauses.xlsx     ← склады и подразделения
├── Sales/
│   ├── Balt 01.01.25-31.10.26.xlsx
│   └── Ekat 01.01.25-30.09.26.xlsx
└── Stock/
    ├── Balt 01.01.25-31.10.26.xlsx
    └── Ekat 01.01.25-30.09.26.xlsx
```

⚠️ **Три правила:**

1. **Файлы продаж и остатков — в корень `Sales/` и `Stock/`**, не во вложенную
   папку `processed/`. Папка `processed/` — это архив уже обработанных файлов,
   импорт туда специально не смотрит.
2. **Имена файлов не переименовывай.** Система узнаёт склад по имени внутри файла,
   но сам файл должен читаться нормально.
3. Файлы с `~$` в начале имени — это временные файлы Excel, их игнорируем.

✅ **Проверка:**
```bash
find Data -type f
```
Должны перечислиться твои файлы.

---

<a id="6"></a>
## 6. Шаг 4. Собрать и запустить

**Где:** терминал, папка `/opt/warehouse_optimizer`.

Собираем образ (это долгая операция, ~5–10 минут):

```bash
docker compose build
```

⏱ Ждём, пока команда закончится. В логах побежит установка пакетов.

Запускаем все контейнеры:

```bash
docker compose up -d
```

Флаг `-d` означает «в фоне» — терминал освободится.

✅ **Проверка:**
```bash
docker compose ps
```
Должно быть **6 строк**, у `db` и `redis` в статусе `healthy`:

```
NAME                        STATUS
warehouse_optimizer-db-1        Up (healthy)
warehouse_optimizer-redis-1     Up (healthy)
warehouse_optimizer-web-1       Up
warehouse_optimizer-celery-1    Up
warehouse_optimizer-celery-beat-1 Up
warehouse_optimizer-nginx-1     Up
```

⚠️ Если `db` долго не становится `healthy` — подожди ещё 30 секунд и повтори.
Первый запуск дольше, потому что применяются миграции.

---

<a id="7"></a>
## 7. Шаг 5. Проверить, что всё живо

Прежде чем лезть в браузер, убедись из терминала, что приложение реально
отвечает и видит твои файлы.

**1. Приложение видит файлы данных:**

```bash
docker compose exec web ls -la /app/Data
```

✅ Увидишь свои `ENS.xlsx`, `Warehauses.xlsx`, папки `Sales` и `Stock`.

**2. Настройка `DATA_DIR` верна:**

```bash
docker compose exec web python -c "from django.conf import settings; print(settings.DATA_DIR)"
```

✅ Должно напечатать **`/app/Data`**.

**3. Миграции прошли:**

```bash
docker compose logs web | tail -20
```

✅ В хвосте лога — строки `Applying ... OK` и `Starting gunicorn`.
Не должно быть `Traceback`.

**4. Страница входа отвечает извне:**

```bash
curl -s -o /dev/null -w "%{http_code}\n" http://localhost/accounts/login/
```

✅ Должно напечатать **200**.

---

<a id="8"></a>
## 8. Шаг 6. Создать администратора

Приложение нужно создать **хотя бы одного пользователя с правами администратора** —
иначе войти не получится.

**Где:** терминал.

```bash
docker compose exec web python manage.py createsuperuser
```

Команда задаст три вопроса:

```
Username: admin
Email address: admin@example.com
Password: **********
Password (again): **********
Superuser created successfully.
```

Вводи значения, когда терминал просит. Пароль при вводе **не отображается** —
это нормально, просто печатай и жми Enter.

⚠️ **Запомни логин и пароль.** Это единственный способ войти в систему.

> Админка Django (`/admin/`) доступна **только суперпользователям**. Обычный
> сотрудник с флагом «staff» туда не попадёт.

---

<a id="9"></a>
## 9. Шаг 7. Войти

**Где:** браузер на **твоём компьютере** (не на сервере).

Открой адрес:

```
http://<IP-адрес-сервера>
```

✅ Должна открыться страница **«Оптимизация складов»** с полями логина и пароля.

Введи данные администратора из шага 8, нажми **«Войти»**.

✅ После входа увидишь боковое меню: Дашборд, Оптимизация, Результаты расчёта,
Настройки, Склады, Номенклатура.

⚠️ Если увидишь **`403 CSRF verification failed`** — неверно заполнен
`CSRF_TRUSTED_ORIGINS` (см. шаг 2).

⚠️ Если увидишь **`400 DisallowedHost`** — IP не совпадает с `ALLOWED_HOSTS`.
Поправь `.env` и перезапусти:
```bash
docker compose restart web
```

---

<a id="10"></a>
## 10. Шаг 8. Загрузить данные

**Сначала загрузи справочники** — номенклатуру и склады. Они лежат в корне `Data/`:

```bash
docker compose exec web python manage.py import_warehouses "Warehauses.xlsx"
docker compose exec web python manage.py import_nomenclature "ENS.xlsx"
```

✅ Увидишь примерно так:
```
Готово. Создано: 199, обновлено: 0, подразделений: 41
Done! Created 29917, updated 0, skipped duplicates in file 7569
```

**Теперь задай пути к продажам и остаткам.** Это делается **через админку**,
не через `.env`. Открой в браузере:

```
http://<IP-адрес-сервера>/admin/
```

Войди (если ещё не вошёл). В списке моделей найди **«Системные настройки»**
(System settings) → кнопка **«Добавить»** (+).

Заполни **первую** запись:

| Поле | Значение |
|---|---|
| Параметр | `sales_data_path` |
| Область | `global` |
| Значение | `"/app/Data/Sales"` |

Сохрани. Затем добавь **вторую** запись так же:

| Поле | Значение |
|---|---|
| Параметр | `stock_data_path` |
| Область | `global` |
| Значение | `"/app/Data/Stock"` |

⚠️ **Кавычки обязательны.** Поле «Значение» — это JSON. Правильно:
`"/app/Data/Sales"` (с кавычками). Без кавычек Django ответит ошибкой
«Введите правильный JSON».

**Теперь загрузи продажи и остатки:**

```bash
docker compose exec web python manage.py import_sales "Sales/Balt 01.01.25-31.10.26.xlsx"
docker compose exec web python manage.py import_stock "Stock/Balt 01.01.25-31.10.26.xlsx"
```

✅ В конце каждой команды — строка `Готово.` с числом записей.

> **Альтернатива без терминала:** открой `/settings/` → карточка «Продажи» →
> кнопка **«Загрузить сейчас»**, карточка «Остатки» → **«Загрузить сейчас»**.

⚠️ **Важно:** после импорта файлы **сами переедут** в `Sales/processed/` и
`Stock/processed/`. Это защита от повторного импорта — так задумано. Чтобы
загрузить заново, сначала верни их из `processed/` в корень папки.

---

<a id="11"></a>
## 11. Шаг 9. Запустить расчёт

**Где:** браузер.

1. Открой **`/assortment/`** (пункт меню «Оптимизация»).
2. Нажми **«Запуск оптимизации»**.
3. Выбери подразделение.
4. Остальные поля можно оставить по умолчанию.
5. Нажми **«Запустить»**.

⏱ **Жди до 10 минут.** Реальный замер на подразделении «Балт и СПб»:
**540 секунд** (9 минут), 6549 товаров, покрытие 95%. Страница висит всё это
время — **это нормально**, не закрывай вкладку.

✅ По окончании откроется карточка документа со статусом **«Выполнено»** и
результатами: таблица матрицы, ABC-классы, количество отобранных позиций.

✅ **Проверка:** в базе документ в статусе `completed`:
```bash
docker compose exec web python manage.py shell -c "
from apps.assortment.models import AssortmentTask
t = AssortmentTask.objects.order_by('-id').first()
print('status:', t.status)
"
```
Должно напечатать `status: completed`.

---



<a id="https"></a>
## 12. Шаг 10. Включить HTTPS (по желанию, но рекомендовано)

Проект уже содержит всю конфигурацию. Серверу остаётся только сертификат и порт 443 — руками править nginx на сервере не надо.

**Файлы в проекте (уже готовы):**

| Файл | Роль |
|---|---|
| `nginx-ssl.conf` | TLS-сервер на 443: сертификат из `./certs/`, TLS 1.2/1.3, таймауты 900 |
| `nginx-http.conf` | порт 80 становится редиректом на HTTPS; `/.well-known/acme-challenge/` остаётся на HTTP для выпуска сертификата |
| `docker-compose.https.yml` | overlay: добавляет порт 443, монтирует оба конфига и `./certs/` |

По умолчанию стек работает по обычному HTTP (`SESSION_COOKIE_SECURE=0`, `CSRF_COOKIE_SECURE=0`) — это безопасно для первого запуска.

**Что делает администратор:**

1. Получить сертификат на доменное имя (корпоративный ЦС или Let's Encrypt) и положить в папку проекта:

   ```
   /opt/warehouse_optimizer/certs/fullchain.pem
   /opt/warehouse_optimizer/certs/privkey.pem   ← chmod 600
   ```

   Сертификат и ключ в git не попадают (см. `.gitignore`: `/certs/`, `/certbot/`).

2. Открыть входящий **443** в файрволе.

3. В `.env` указать домен и включить защищённые cookie:

   ```ini
   ALLOWED_HOSTS=<домен>,localhost,127.0.0.1
   CSRF_TRUSTED_ORIGINS=https://<домен>
   SESSION_COOKIE_SECURE=1
   CSRF_COOKIE_SECURE=1
   # после проверки входа можно добавить:
   # SECURE_SSL_REDIRECT=1
   # SECURE_HSTS_SECONDS=31536000
   ```

4. Запустить стек уже с overlay (443 поднимется, 80 начнёт редиректить на HTTPS):

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.https.yml up -d
   docker compose -f docker-compose.yml -f docker-compose.https.yml up -d --force-recreate nginx
   ```

5. Проверить:

   ```bash
   curl -I http://<домен>    # ожидаемо 301 на https://
   curl -I https://<домен>   # ожидаемо 200/302, сертификат валиден
   ```

> ⚠️ `SESSION_COOKIE_SECURE=1` / `CSRF_COOKIE_SECURE=1` **без** настроенного TLS сломают вход: браузер перестанет отправлять cookie по HTTP. Сначала сертификат и overlay, потом флаги.
> Самоподписанный сертификат возможен только для теста — браузер будет показывать предупреждение.

<a id="12"></a>
## 13. Чего делать нельзя

| ❌ Не делай | Почему |
|---|---|
| `docker compose down --remove-orphans` | Удалит **все** контейнеры проекта, которых нет в этом compose-файле. Это уже приводило к потере 9 рабочих контейнеров |
| Запускать `docker compose` из чужой папки | Имя проекта берётся из имени папки — можно случайно подмять соседний стек |
| `docker compose restart nginx` после правки `nginx.conf` | Конфиг подключается как общая папка, и при перезапуске он теряется → контейнер падает. Правильно: `docker compose up -d --force-recreate nginx` |
| Копировать папку `postgres_data/` у работающей базы | Получится битый слепок. Только `pg_dump` (см. раздел 13) |
| Класть файлы продаж/остатков в `processed/` | Туда импорт специально не смотрит |
| Менять `.env` на работающем сервере без перезапуска | Настройки читаются только при старте |
| Ставить зависимости из `requirements.txt` | Это «слепок» всей машины (170+ пакетов). Нужен `requirements/base.txt` (~22 пакета) |

---

<a id="13"></a>
## 14. Обновление и резервное копирование

### Обновить до новой версии

```bash
cd /opt/warehouse_optimizer
git pull
docker compose up -d --build
```

Миграции применяются сами при старте. Если стек запущен с HTTPS-overlay, то и обновление — с ним же:

```bash
docker compose -f docker-compose.yml -f docker-compose.https.yml up -d --build
```

Если в обновлении менялся `nginx.conf`:

```bash
docker compose up -d --force-recreate nginx
```

### Бэкап базы

```bash
docker compose exec db pg_dump -U warehouse_user warehouse_optimizer > backup_$(date +%Y%m%d).sql
```

### Восстановить базу

Флаг `-T` обязателен — без него ввод не дойдёт:

```bash
cat backup.sql | docker compose exec -T db psql -U warehouse_user warehouse_optimizer
```

### Бэкап файлов данных

```bash
tar -czf data_backup_$(date +%Y%m%d).tar.gz /opt/warehouse_optimizer/Data/
```

### Автозагрузка по расписанию

Работает сама, по московскому времени:

| Источник | Время (Москва) |
|---|---|
| Продажи | 03:00 |
| Остатки | 04:00 |
| Номенклатура (ENS) | 03:30 |
| Склады (Warehauses) | 03:45 |

Ручной запуск: `/settings/` → кнопки **«Загрузить сейчас»** и
**«Автозагрузка (только новые)»**.

---

<a id="14"></a>
## 15. Если что-то не работает

Выполни сначала эту диагностику — она отвечает на 80% вопросов:

```bash
docker compose ps            # все ли контейнеры Up, db/redis healthy?
docker compose logs web      # есть ли Traceback?
docker compose exec web ls -la /app/Data   # видит ли приложение файлы?
```

| Что видишь | Причина | Что делать |
|---|---|---|
| `403 CSRF verification failed` при входе | Пустой или неверный `CSRF_TRUSTED_ORIGINS` | Заполнить со схемой (`http://<IP>`), перезапустить `web` |
| `400 DisallowedHost` | IP не совпадает с `ALLOWED_HOSTS` | Добавить IP в `.env`, перезапустить `web` |
| `502 Bad Gateway` | nginx стучится на старый адрес `web` | `docker compose up -d --force-recreate nginx` |
| Вход не пускает, пароль верный | Вход не суперпользователем | Создать superuser (шаг 6) или выдать права через `/admin/` |
| Вход не пускает после включения HTTPS | `SESSION_COOKIE_SECURE=1` без TLS, браузер не шлёт cookie по HTTP | Поставить флаги обратно в `0`, включить HTTPS по шагу 10 |
| `403 CSRF verification failed` по HTTPS | В `CSRF_TRUSTED_ORIGINS` остался `http://` | Заменить на `https://<домен>`, перезапустить `web` |
| `no such table: ...` в логе | Миграции не применились | `docker compose exec web python manage.py migrate` |
| `ImportError` в логе | Не хватает пакетов в venv (только Windows-вариант) | Ставить из `requirements/base.txt` |
| «Путь к данным … не существует» | Не задан `SystemSetting` или нет папки | См. шаг 8; создать папку на хосте |
| «Файлы *.xlsx не найдены» | Файлы лежат в `processed/` | Переложить в корень `Sales/`/`Stock/` |
| Документ вечно «Выполняется» | Расчёт превысил лимит времени | См. ниже |
| Сборка падает на `collectstatic` | Реальная ошибка, её нельзя маскировать | Смотреть лог шага `RUN ... collectstatic` |

### Документ завис в статусе «Выполняется»

Признак: в логе web есть `WORKER TIMEOUT`. Значит, расчёт прерван по лимиту
времени (gunicorn/nginx).

На актуальной версии лимит — **900 секунд**. Если документ всё равно завис,
посмотри, сколько он реально считает, и сообщи разработчику.

Починить зависшую запись — сменить статус на `failed`:

```bash
docker compose exec web python manage.py shell -c "
from apps.assortment.models import AssortmentTask
print(AssortmentTask.objects.filter(status='running').update(status='failed'))
"
```

После этого кнопка **«Пересчитать»** снова станет доступна.

---

## 16. Что проверено на реальном запуске

Инструкция опирается не на предположения, а на фактический прогон:

- 6 контейнеров поднимаются, `db` и `redis` — `healthy`
- 100 миграций применяются на PostgreSQL 16
- загружены: 29 917 товаров, 199 складов, 242 298 продаж, 318 783 остатка
- оптимизация «Балт и СПб»: **540 секунд**, статус `completed`, покрытие 95%
- все страницы отвечают HTTP 200
- реальный вход через форму с CSRF-токеном работает
- сборка образа и `collectstatic` (137 файлов) проходят

---

## Шпаргалка: команды одной строкой

```bash
# Перейти в папку проекта (всегда!)
cd /opt/warehouse_optimizer

# Статус
docker compose ps

# Логи
docker compose logs web

# Зайти «внутрь» контейнера web
docker compose exec web bash

# Выполнить команду управления Django
docker compose exec web python manage.py <команда>

# Перезапуск
docker compose restart web          # только web
docker compose up -d                # пересоздать всё, что изменилось

# Остановить всё (данные сохраняются)
docker compose down

# Запустить всё заново
docker compose up -d
```



