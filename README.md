# Warehouse Optimization System

Система оптимизации складских запасов для **KERAMA MARAZZI**.
Два главных блока:
1. **Ассортиментная матрица** — CP-SAT (OR-Tools) подбор минимального набора SKU при заданном покрытии спроса.
2. **Нормативы хранения** — прогноз спроса (8 моделей) → страховой запас (SS), точка заказа (ROP), максимальный запас.

---

## 1. Быстрый старт (актуально для локальной среды Windows)

> ⚠️ Критично: проект работает **только из venv** и **только с настройками `development`**.
> Запуск просто `python manage.py runserver` падает (WindowsApp-stub + несовместимый системный numpy + не найдёт settings).

```bash
cd "E:/Docker_files/docs/Warehouse optimization (mimo)/warehouse_optimizer"

# 1. Поднять сервер одним двойным кликом (рекомендуется):
start_server.bat
#    он делает: env -u PYTHONPATH + venv + --settings=config.settings.development на :8006

# 2. ИЛИ вручную (bash / git-bash):
env -u PYTHONPATH TMP=/e/tmp TEMP=/e/tmp \
  ./venv/Scripts/python.exe manage.py runserver 127.0.0.1:8006 --settings=config.settings.development
```

- **Сервер:** http://127.0.0.1:8006/ (НЕ :8000, как в старых инструкциях)
- **Админка:** http://127.0.0.1:8006/admin
- **Логин в venv:** `./venv/Scripts/python.exe manage.py createsuperuser`

### Через Docker
```bash
cp .env.example .env   # заполнить переменные
docker-compose up -d
```

---

## 2. Архитектура (приложения)

| Приложение | Назначение |
|---|---|
| `core` | Базовые модели (`SystemSetting`, `Warehouse`), общие настройки, страницы настроек |
| `warehouses` | Справочник складов (`import_warehouses`) |
| `nomenclature` | Справочник SKU (`SKU`, `ProductGroup`, `BusinessLine`), `import_nomenclature` |
| `sales` | История продаж (`SalesHistory`), `import_sales` |
| `stock` | Остатки (`StockLevel`, `import_stock`, `fill_stock_gaps`) |
| `assortment` | CP-SAT оптимизация матрицы (`tasks.py`, `views.py`) |
| `storage_standards` | **Расчёт нормативов**: прогноз + SS/ROP/max (`forecasting.py`, `views.py`) |
| `notifications` | Email / Telegram уведомления |
| `exports` | Выгрузка в Excel/PDF |
| `analytics` | Дашборд KPI |

**Главная логика расчёта нормативов** — `apps/storage_standards/views.py::_calculate_all_standards()`.

---

## 3. Принцип расчёта нормативов (пошагово)

Функция `StorageStandardCalculatorView.standards_calculate` → `_calculate_all_standards(task)`.

### 3.1. Источники данных
- Продажи: `SalesHistory` (помесячно агрегируются).
- Остатки: `StockLevel` (для даты первого появления на складе — критерий новинки и среза истории).
- Номенклатура: `SKU` (единица хранения, коробка/палета, группа).

### 3.2. Агрегация и очистка
- Продажи агрегируются в месяцы → `monthly_sales_cleaned`.
- Очистка выбросов: **перцентильный** подход (`smoothing_percentile`, default 95) — экстремальные пики срезаются, чтобы не ломать прогноз.

### 3.3. Прогноз — 8 моделей (`forecasting.py`)
| Модель | Ключ | Что моделирует |
|---|---|---|
| Simple Average | `simple_average` | среднее по всей истории |
| Moving Average | `moving_average` | скользящее среднее |
| SES | `ses` | эксп. сглаживание (без тренда) |
| Holt | `holt` | эксп. сглаживание **с трендом** |
| Holt-Winters | `holt_winters` | **Holt-Linear + внешняя групповая сезонность** (см. 3.5) |
| Croston | `croston` | прерывистый спрос |
| SBA | `sba` | прерывистый спрос (вариант Croston) |
| TSB | `tsb` | прерывистый спрос (по вероятности наличия) |

### 3.4. Выбор модели — по WAPE
- Для каждого SKU считается backtest на **3 последних месяца** выбранного периода.
- Побеждает модель с минимальным **WAPE** (взвешенная абс. %-ошибка).
- Результат: `best_model` + прогноз на горизонт 3 мес.

### 3.5. Групповая сезонность (важно!)
Сезонность считается **один раз на группу** `ProductGroup` (`compute_group_seasonal`):
- Вектор из 12 месяцев (коэффициенты сезонности), **единый для всех SKU группы**.
- Якорь: месяцы `date_to + 1, 2, 3` (после конца периода).
- Применяется **снаружи** модели — умножением прогноза на сезонный коэффициент нужного месяца.
- **Holt-Winters = Holt-Linear** (`seasonal=None` в statsmodels). Внутренняя сезонность statsmodels **выключена** — иначе получалась двойная сезонность (внутренняя + групповая). Так задумано.

### 3.6. Страховой запас (SS)
Два метода (выбирается автоматически):
- **Параметрический** — по сервис-уровню (`service_level`) и lead time (`lead_time_days`), нормальное распределение.
- **Эмпирический** — по перцентилю (`safety_stock_percentile`, default 90) отклонений спроса.
- Метод записывается в `ss_method` (`parametric` / `empirical` / `none`).

### 3.7. Точка заказа (ROP) и максимальный запас
```
ROP  = safety_stock + avg_daily_forecast * lead_time_days
max  = safety_stock + forecast_for_coverage   # кратно палете (standard_package_size)
```

### 3.8. Новинки
- **Больше НЕ special-case** (коммит `c01d7cc`): новинки считаются **как все остальные SKU**.
- Критерий новинки: первый остаток на складе позже `date_to − new_product_months` (default 12).
- История прогноза **режется по первому остатку** — берётся только период, когда товар реально был на складе.
- `max_stock = палета` оставлено **только** как защита для SKU без прогноза (`best_model == 'нет данных'`).

### 3.9. Округление по единице хранения
- Модель `UnitRoundingSetting(unit, round)` (`apps/nomenclature/models.py`).
- Страница настроек: **`/settings/unit-rounding/`** — список всех единиц (обновляется при импорте номенклатуры), галка = округлять.
- `round=True` → `safety_stock` и `rop` округляются **вверх до целых**, `max_stock` **кратно целой коробке** (или до целого, если коробка дробная).
- Пример: `шт` / `рул` — целые; `м2` — дробные (не округляются).
- Новые единицы из номенклатуры добавляются **автоматически без галки** (старые настройки не теряются).

---

## 4. Настройки (`SystemSetting`, таблица в БД)

Задаются через админку / UI, читаются через `get_setting(key, default)`:

| Ключ | Default | Назначение |
|---|---|---|
| `service_level` | 95 | сервис-уровень для SS (%) |
| `lead_time_days` | 3 | время пополнения (дни) |
| `safety_stock_percentile` | 90.0 | перцентиль для эмпирического SS |
| `smoothing_percentile` | 95.0 | перцентиль очистки выбросов продаж |
| `cv_threshold` | 0.7 | порог коэфф. вариации (выбор метода SS) |
| `adi_threshold` | 15 | порог интервала спроса (прерывистый/непрерывный) |
| `forecast_models_seasonal` | `holt_winters,moving_average,ses,simple_average` | модели, к которым применяется сезонность |
| `new_product_months` | 12 | окно «новинки» (мес) |
| `rounding_threshold` | — | порог округления max к палете |

Плюс страница округления по единицам: **`/settings/unit-rounding/`**.

---

## 5. Где править (developer onboarding)

| Что добавить | Где |
|---|---|
| Новую модель прогноза | `apps/storage_standards/forecasting.py`: класс `XxxModel(Model)`, добавить в `enabled_models` default и (опц.) в `forecast_models_seasonal` |
| Новую настройку | `apps/core/models.py::SystemSetting` + читать через `get_setting()` в расчёте |
| Единицу округления | авто из `import_nomenclature` → `UnitRoundingSetting`; UI `/settings/unit-rounding/` |
| Логику расчёта SS/ROP/max | `apps/storage_standards/views.py::_calculate_all_standards()` (главная функция) |
| Сезонность | `compute_group_seasonal()` + блок применения в `run_forecasting()` |

---

## 6. Структура проекта

```
warehouse_optimizer/
├── config/                  # Django settings (development.py используется локально)
├── apps/
│   ├── core/                # SystemSetting, Warehouse, страницы настроек
│   ├── warehouses/           # import_warehouses
│   ├── nomenclature/         # SKU, ProductGroup; import_nomenclature
│   ├── sales/                # SalesHistory; import_sales
│   ├── stock/                # StockLevel; import_stock, fill_stock_gaps
│   ├── assortment/           # CP-SAT матрица (tasks.py, views.py)
│   ├── storage_standards/    # ПРОГНОЗ + НОРМАТИВЫ (forecasting.py, views.py)
│   ├── notifications/        # Email/Telegram
│   ├── exports/              # Excel/PDF
│   └── analytics/            # Дашборд
├── templates/  static/  staticfiles/  media/
├── requirements/             # base.txt / dev.txt
├── start_server.bat          # лаунчер сервера (Windows)
├── Dockerfile  docker-compose.yml  nginx/
└── manage.py
```

**Исключено из git** (`.gitignore`): `venv/`, `db.sqlite3`, `.env`, `media/`, `staticfiles/`, `.hermes/`.

---

## 7. Импорт данных (команды)

Путь к файлу можно задать тремя способами: **абсолютный**, **относительный** (от текущей папки)
или **только имя файла** — в последних двух случаях файл ищется в `DATA_DIR`
(по умолчанию `<проект>/Data`, в Docker — `/app/Data`, задаётся переменной `DATA_DIR`).

```bash
./venv/Scripts/python.exe manage.py import_warehouses "Warehauses.xlsx"
./venv/Scripts/python.exe manage.py import_nomenclature "ENS.xlsx"
./venv/Scripts/python.exe manage.py import_sales "Sales/Balt.xlsx" --warehouse-id 1
./venv/Scripts/python.exe manage.py import_stock "Stock/Balt stock.xlsx" --warehouse-id 1
# (опц.) заполнить пропуски остатков:
./venv/Scripts/python.exe manage.py fill_stock_gaps
```

В Docker те же команды выполняются внутри контейнера, а файлы берутся из примонтированной папки:

```bash
docker-compose exec web python manage.py import_sales "Sales/Balt.xlsx" --warehouse-id 1
```

После импорта номенклатуры единицы хранения автоматически появляются в `/settings/unit-rounding/`.

Миграции: `./venv/Scripts/python.exe manage.py migrate --settings=config.settings.development`

---

## 8. Технологии
- Python 3.11 (в venv), Django 4.2
- БД: SQLite (dev) / PostgreSQL (prod)
- OR-Tools (CP-SAT), statsmodels (прогноз)
- Tailwind CSS, HTMX, Chart.js
- Celery (инфраструктура есть, но расчёт нормативов сейчас **синхронный** в запросе)

---

## 9. Известные ограничения / заметки
- **Синхронный расчёт** `~2 мин` на ~3700 SKU (блокирует HTTP-запрос; долгий расчёт может оборваться по таймауту браузера). Кандидат на асинхрон/Celery.
- **Holt-Winters = Holt-Linear по дизайну** (групповая сезонность накладывается снаружи, чтобы избежать двойной сезонности).
- На короткой истории (<12 мес) Holt-Linear может вырождаться — это нормально, модель не побеждает по WAPE.
