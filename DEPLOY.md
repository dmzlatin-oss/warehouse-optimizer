# Инструкция по деплою Warehouse Optimizer на VPS

> **Важно:** проект работает на **SQLite** (файл БД), **whitenoise** (статика), **gunicorn** (WSGI).
> **Redis и PostgreSQL НЕ нужны** — Celery работает в синхронном режиме.

---

## 1. Системные требования

| Параметр | Минимум |
|---|---|
| ОС | Ubuntu 20.04+ / Debian 11+ |
| RAM | 2 ГБ |
| Диск | 10 ГБ (под БД + статика + логи) |
| Python | 3.11 |
| Доступ | SSH (root или sudo-пользователь) |

---

## 2. Подготовка сервера

```bash
# Обновление системы
sudo apt update && sudo apt upgrade -y

# Установка Python 3.11 и зависимостей
sudo apt install -y python3.11 python3.11-venv python3.11-dev
sudo apt install -y git curl build-essential libpq-dev

# Проверка версии
python3.11 --version  # должно быть 3.11.x
```

---

## 3. Клонирование проекта

```bash
# Создаём директорию проекта
sudo mkdir -p /opt/warehouse-optimizer
sudo chown $USER:$USER /opt/warehouse-optimizer

# Клонируем репозиторий
cd /opt/warehouse-optimizer
git clone https://github.com/dmzlatin-oss/warehouse-optimizer.git .
```

> **Примечание:** если репозиторий приватный, GitHub запросит логин/пароль.
> Или используйте токен: `git clone https://<TOKEN>@github.com/dmzlatin-oss/warehouse-optimizer.git .`

---

## 4. Виртуальное окружение и зависимости

```bash
cd /opt/warehouse-optimizer

# Создаём venv
python3.11 -m venv venv

# Активируем
source venv/bin/activate

# Устанавливаем зависимости
pip install --upgrade pip
pip install -r requirements.txt

# Проверка (не должно быть ошибок)
python manage.py check --settings=config.settings.production
```

---

## 5. Настройка окружения

Создайте файл `.env` в корне проекта:

```bash
cd /opt/warehouse-optimizer
nano .env
```

Содержимое `.env`:

```ini
# Обязательно: сгенерируйте случайный ключ (50+ символов)
# Можно сгенерировать: python -c "from django.core.management.utils import get_random_secret_key; print(get_random_secret_key())"
DJANGO_SECRET_KEY=ваш_случайный_ключ_здесь

# Режим: production
DJANGO_SETTINGS_MODULE=config.settings.production

# Разрешённые домены (через запятую, без пробелов)
ALLOWED_HOSTS=ваш_домен.ru,IP_адрес_сервера

# Часовой пояс
TIME_ZONE=Europe/Moscow
```

> **Важно:** никогда не коммитьте `.env` в git! Он уже в `.gitignore`.

---

## 6. Миграции и статика

```bash
cd /opt/warehouse-optimizer
source venv/bin/activate

# Применяем миграции (создаёт файл db.sqlite3)
python manage.py migrate --settings=config.settings.production

# Собираем статику (CSS, JS, картинки)
python manage.py collectstatic --noinput --settings=config.settings.production
```

---

## 7. Создание суперпользователя

```bash
cd /opt/warehouse-optimizer
source venv/bin/activate

python manage.py createsuperuser --settings=config.settings.production
# Следуйте промптам (email, пароль)
```

---

## 8. Загрузка данных (импорт)

> **Порядок команд важен!** Сначала справочники, потом транзакции.

```bash
cd /opt/warehouse-optimizer
source venv/bin/activate

# 1. Склады
python manage.py import_warehouses --settings=config.settings.production

# 2. Номенклатура (SKU)
python manage.py import_nomenclature --settings=config.settings.production

# 3. Продажи (история)
python manage.py import_sales --settings=config.settings.production

# 4. Остатки
python manage.py import_stock --settings=config.settings.production

# 5. (Опционально) Заполнение пропусков в остатках
python manage.py fill_stock_gaps --settings=config.settings.production
```

> **Примечание:** команды импорта ожидают файлы в определённых папках.
> Уточните у разработчика формат и расположение файлов для импорта.

---

## 9. Запуск через Gunicorn (production WSGI)

### Проверка запуска вручную

```bash
cd /opt/warehouse-optimizer
source venv/bin/activate

gunicorn config.wsgi:application \
  --bind 127.0.0.1:8006 \
  --workers 2 \
  --timeout 120 \
  --access-logfile /opt/warehouse-optimizer/logs/access.log \
  --error-logfile /opt/warehouse-optimizer/logs/error.log
```

Откройте `http://IP_сервера:8006/` — должно работать.

Остановите (Ctrl+C) и настройте автозапуск через systemd.

### Автозапуск через systemd

Создайте файл сервиса:

```bash
sudo nano /etc/systemd/system/warehouse-optimizer.service
```

Содержимое:

```ini
[Unit]
Description=Warehouse Optimizer Django App
After=network.target

[Service]
User=www-data
Group=www-data
WorkingDirectory=/opt/warehouse-optimizer
Environment="PATH=/opt/warehouse-optimizer/venv/bin"
Environment="DJANGO_SETTINGS_MODULE=config.settings.production"
ExecStart=/opt/warehouse-optimizer/venv/bin/gunicorn config.wsgi:application \
  --bind 127.0.0.1:8006 \
  --workers 2 \
  --timeout 120
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
```

Активируйте и запустите:

```bash
sudo systemctl daemon-reload
sudo systemctl enable warehouse-optimizer
sudo systemctl start warehouse-optimizer

# Проверка статуса
sudo systemctl status warehouse-optimizer

# Логи
sudo journalctl -u warehouse-optimizer -f
```

---

## 10. (Рекомендуется) Nginx как reverse proxy

Установите Nginx:

```bash
sudo apt install -y nginx
```

Создайте конфигурацию:

```bash
sudo nano /etc/nginx/sites-available/warehouse-optimizer
```

Содержимое:

```nginx
server {
    listen 80;
    server_name ваш_домен.ru;

    client_max_body_size 50M;

    location /static/ {
        alias /opt/warehouse-optimizer/staticfiles/;
        expires 30d;
    }

    location /media/ {
        alias /opt/warehouse-optimizer/media/;
    }

    location / {
        proxy_pass http://127.0.0.1:8006;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Активируйте:

```bash
sudo ln -s /etc/nginx/sites-available/warehouse-optimizer /etc/nginx/sites-enabled/
sudo nginx -t  # проверка конфигурации
sudo systemctl restart nginx
```

Откройте `http://ваш_домен.ru/` — приложение доступно.

---

## 11. SSL (HTTPS) — опционально

```bash
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d ваш_домен.ru
```

---

## 12. Обновление проекта (при новых версиях)

```bash
cd /opt/warehouse-optimizer
source venv/bin/activate

# Получаем обновления
git pull origin master

# Обновляем зависимости (если изменились)
pip install -r requirements.txt

# Применяем миграции
python manage.py migrate --settings=config.settings.production

# Пересобираем статику
python manage.py collectstatic --noinput --settings=config.settings.production

# Перезапускаем сервис
sudo systemctl restart warehouse-optimizer
```

---

## 13. Резервное копирование БД

```bash
# Бэкап (добавьте в cron)
cp /opt/warehouse-optimizer/db.sqlite3 /backup/db_$(date +%Y%m%d).sqlite3

# Восстановление
cp /backup/db_20260903.sqlite3 /opt/warehouse-optimizer/db.sqlite3
sudo systemctl restart warehouse-optimizer
```

---

## 14. Устранение неполадок

| Проблема | Решение |
|---|---|
| `ModuleNotFoundError` | Активируйте venv: `source venv/bin/activate` |
| `Permission denied` | Проверьте права: `sudo chown -R www-data:www-data /opt/warehouse-optimizer` |
| `Port already in use` | `sudo lsof -i :8006` → убейте процесс или смените порт |
| Статика не грузится | Проверьте `collectstatic` и права на `staticfiles/` |
| 500 ошибки | Смотрите логи: `sudo journalctl -u warehouse-optimizer -n 50` |

---

## Контакты разработчика

При проблемах с деплоем обращайтесь к разработчику проекта.
