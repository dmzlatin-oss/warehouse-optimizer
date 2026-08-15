# Warehouse Optimization System

Система оптимизации складов для компании KERAMA MARAZZI.

## Функционал

### 1. Формирование ассортиментной матрицы
- Оптимизация через CP-SAT (OR-Tools)
- Минимизация SKU при заданном покрытии спроса
- Поддержка критериев: количество заказов, объем, выручка, прибыль

### 2. Расчет нормативов хранения
- 8 моделей прогнозирования (Simple Average, Moving Average, SES, Holt, Holt-Winters, Croston, SBA, TSB)
- Автоматический выбор модели по WAPE
- Расчет Safety Stock (параметрический и эмпирический методы)
- Расчет точки заказа (ROP) и максимального норматива

### 3. Дополнительно
- Дашборд с KPI
- Экспорт в Excel/PDF
- Уведомления (Email, Telegram)
- Расписание расчетов (Celery Beat)

## Установка

### Через Docker

```bash
cd warehouse_optimizer
cp .env.example .env  # Настройте переменные
docker-compose up -d
```

### Локальная установка

```bash
cd warehouse_optimizer
python -m venv venv
source venv/bin/activate  # или venv\Scripts\activate на Windows
pip install -r requirements/base.txt
```

## Настройка БД

```bash
# Создайте PostgreSQL базу данных
createdb warehouse_optimizer

# Примените миграции
python manage.py migrate

# Создайте суперпользователя
python manage.py createsuperuser
```

## Импорт данных

```bash
# Импорт складов
python manage.py import_warehouses "Data/Warehauses.xlsx"

# Импорт номенклатуры
python manage.py import_nomenclature "Data/ENS.xlsx"

# Импорт продаж
python manage.py import_sales "Data/Sales/Balt.xlsx" --warehouse-id 1
python manage.py import_sales "Data/Sales/Ekaterinburg.xlsx" --warehouse-id 2

# Импорт остатков
python manage.py import_stock "Data/Stock/Balt stock.xlsx" --warehouse-id 1
python manage.py import_stock "Data/Stock/Ekaterinburg stock.xlsx" --warehouse-id 2
```

## Запуск

```bash
# Django сервер
python manage.py runserver

# Celery worker (в отдельном терминале)
celery -A config worker -l info

# Celery beat (в отдельном терминале)
celery -A config beat -l info
```

## Доступ

- Веб-интерфейс: http://localhost:8000
- Админ-панель: http://localhost:8000/admin

## Структура проекта

```
warehouse_optimizer/
├── config/              # Настройки Django
├── apps/
│   ├── core/            # Базовые модели, настройки
│   ├── warehouses/      # Управление складами
│   ├── nomenclature/    # Справочник SKU
│   ├── sales/           # История продаж
│   ├── stock/           # Уровни запасов
│   ├── assortment/      # CP-SAT оптимизация
│   ├── storage_standards/ # Прогнозирование + SS
│   ├── notifications/   # Уведомления
│   ├── exports/         # Экспорт данных
│   └── analytics/       # Дашборд
├── templates/           # HTML шаблоны
├── static/              # CSS, JS
└── requirements/        # Зависимости
```

## Технологии

- Python 3.12
- Django 4.2
- PostgreSQL 16
- Redis 7
- Celery 5.3
- OR-Tools (CP-SAT)
- statsmodels
- Tailwind CSS
- HTMX
- Chart.js
