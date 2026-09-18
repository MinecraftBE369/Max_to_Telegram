#!/bin/bash

# Переходим в директорию скрипта
CDIR="$(cd "$(dirname "$0")" && pwd)"
cd "$CDIR"

# Запрещаем Android усыплять процессор в фоновом режиме
termux-wake-lock 2>/dev/null

# Создаем папку для временных медиафайлов из MAX, если ее еще нет
mkdir -p temp_files

# Проверяем и активируем виртуальное окружение
if [ -d "venv" ]; then
    source venv/bin/activate
else
    echo " Ошибка: Виртуальное окружение venv не найдено в $CDIR"
    exit 1
fi

echo " Запуск системы (TG + MAX)..."
python main.py