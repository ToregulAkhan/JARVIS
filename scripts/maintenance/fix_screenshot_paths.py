"""
Одноразовый скрипт-миграция: чинит пути к скриншотам в БД, сохранённые
в Windows-формате (data\\screenshots\\file.png), заменяя "\\" на "/".

Почему это было нужно: часть записей ScreenshotAnalysis.image_path была
сохранена с обратным слэшем. На Linux-сервере обратный слэш — не разделитель
директорий, а обычный символ в имени файла, поэтому такие пути не находились
на диске, и фронтенд не мог показать скриншот похожей ситуации.

Начиная с текущей версии кода (app/file_storage.py: normalize_stored_path)
чтение путей само нормализует и "\\", и "/", так что старые записи уже будут
читаться корректно и без этого скрипта. Но лучше держать значения в БД
в каноничном виде — этот скрипт делает это один раз.

Запуск:
    cd jarvis
    python scripts/maintenance/fix_screenshot_paths.py
"""
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).resolve().parents[2] / "trading_ai.db"


def main() -> None:
    if not DB_PATH.exists():
        print(f"БД не найдена: {DB_PATH}")
        return

    con = sqlite3.connect(DB_PATH)
    try:
        cur = con.cursor()
        cur.execute("SELECT id, image_path FROM screenshot_analyses")
        rows = cur.fetchall()

        updated = 0
        for row_id, image_path in rows:
            if image_path and "\\" in image_path:
                new_path = image_path.replace("\\", "/")
                cur.execute(
                    "UPDATE screenshot_analyses SET image_path = ? WHERE id = ?",
                    (new_path, row_id),
                )
                updated += 1
                print(f"  #{row_id}: {image_path!r} -> {new_path!r}")

        con.commit()
        print(f"\nГотово. Исправлено записей: {updated} из {len(rows)}.")
    finally:
        con.close()


if __name__ == "__main__":
    main()
