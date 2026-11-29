# -*- coding: utf-8 -*-
"""Фикс клавиатур в bot.py: keyboard= -> inline_keyboard= (только у InlineKeyboardMarkup)."""
import io, sys

PATH = "bot.py"
OLD = "InlineKeyboardMarkup(keyboard="
NEW = "InlineKeyboardMarkup(inline_keyboard="

try:
    with io.open(PATH, "r", encoding="utf-8") as fh:
        src = fh.read()
except FileNotFoundError:
    print("Ошибка: файл bot.py не найден рядом со скриптом. Запускайте из папки jobs_bot.")
    sys.exit(1)

count = src.count(OLD)
print("Найдено проблемных мест:", count)
if count == 0:
    print("Исправлять нечего — возможно, уже починено. Проверьте запуск бота командой: python bot.py")
else:
    src = src.replace(OLD, NEW)
    with io.open(PATH, "w", encoding="utf-8") as fh:
        fh.write(src)
    print("Исправлено:", count, "мест. Теперь запустите: python bot.py")
    print("Проверка синтаксиса...")
    import py_compile
    try:
        py_compile.compile(PATH, doraise=True)
        print("Синтаксис OK.")
    except py_compile.PyCompileError as e:
        print("ВНИМАНИЕ: синтаксическая ошибка:", e)
