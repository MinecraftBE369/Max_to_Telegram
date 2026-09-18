#!/usr/bin/env bash

echo "🧹 Убиваем все процессы Python..."
pkill -9 -f python 2>/dev/null

echo "💥 Закрываем все сессии tmux..."
tmux kill-server 2>/dev/null

echo "🔍 Проверка оставшихся процессов:"
if pgrep -f python > /dev/null; then
    echo "⚠️ Некоторые процессы всё ещё висят:"
    pgrep -a python
else
    echo "✅ Всё чисто! Ни одного процесса Python не осталось."
fi