## Установка

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Запуск

```bash
# Демо: 1 сторінка каталогу, 2 паралельних драйвери
python olx_parser.py --pages 1 --workers 2

# Більше даних
python olx_parser.py --pages 5 --workers 4 --output kyiv.csv \
  --category-url https://www.olx.ua/uk/nedvizhimost/kvartiry/kiev/

# Дебаг (видиме вікно + DEBUG-логи)
python olx_parser.py --pages 1 --workers 1 --headed -v
```

Параметри:

| Параметр | Default | Опис |
|---|---|---|
| `--pages` | `1` | Скільки сторінок каталогу обійти. |
| `--workers` | `3` | Кількість паралельних Selenium-драйверів. |
| `--output` | `output.csv` | Файл результату. |
| `--category-url` | категорія "квартири" | URL категорії OLX. |
| `--headed` | off | Показати вікно браузера для дебагу. |
| `-v / --verbose` | off | DEBUG-логи (включно з результатом JS). |

## Формат CSV

`url, title, price, currency, city, district, area_m2, rooms, floor, total_floors, posted_at`

Будь-яке поле може бути порожнім - рядок усе одно записується.