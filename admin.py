#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Админка для управления SEO Updater
Запуск: python admin.py
"""

import sys
import os

# Устанавливаем UTF-8 для консоли Windows
if sys.platform == "win32":
    os.system("chcp 65001 >nul")
    sys.stdout.reconfigure(encoding="utf-8")

# Проверка виртуального окружения
if sys.prefix == sys.base_prefix:
    print("Виртуальное окружение не активировано!")
    print("   Выполните: .venv\\Scripts\\activate")
    print("   Или: .venv\\Scripts\\python.exe admin.py")
    sys.exit(1)

import os
import subprocess
from pathlib import Path
from dotenv import load_dotenv

# Загружаем .env
load_dotenv()

ENV_FILE = ".env"


def read_env():
    """Читает текущие значения из .env"""
    config = {}
    if os.path.exists(ENV_FILE):
        with open(ENV_FILE, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, value = line.split("=", 1)
                    config[key.strip()] = value.strip()
    return config


def write_env(config):
    """Записывает значения в .env"""
    with open(ENV_FILE, "w", encoding="utf-8") as f:
        f.write("# WooCommerce\n")
        f.write("WOO_URL=" + config.get("WOO_URL", "") + "\n")
        f.write("WOO_KEY=" + config.get("WOO_KEY", "") + "\n")
        f.write("WOO_SECRET=" + config.get("WOO_SECRET", "") + "\n")
        f.write("\n")
        f.write("# LLM\n")
        f.write("OPENROUTER_API_KEY=" + config.get("OPENROUTER_API_KEY", "") + "\n")
        f.write("LLM_MODEL=" + config.get("LLM_MODEL", "google/gemini-3-flash-preview") + "\n")
        f.write("LLM_FALLBACK_MODELS=" + config.get("LLM_FALLBACK_MODELS", "") + "\n")
        f.write("\n")
        f.write("# Options\n")
        f.write("DRY_RUN=" + config.get("DRY_RUN", "True") + "\n")
        f.write("PROMPT_FILE=seo_prompt.txt\n")
        f.write("EXPORT_FILE=seo_export.json\n")
        f.write("AUTO_APPROVE=" + config.get("AUTO_APPROVE", "False") + "\n")
        f.write("SEO_PLUGIN=" + config.get("SEO_PLUGIN", "yoast") + "\n")
        f.write("REQUEST_DELAY_SECONDS=" + config.get("REQUEST_DELAY_SECONDS", "1") + "\n")
        f.write("\n")
        f.write("# Filters\n")
        f.write("CATEGORY_ID=" + config.get("CATEGORY_ID", "") + "\n")
        f.write("PRODUCT_STATUS=" + config.get("PRODUCT_STATUS", "publish") + "\n")
        f.write("MODIFIED_AFTER=" + config.get("MODIFIED_AFTER", "") + "\n")
        f.write("INCLUDE_ATTRIBUTES=" + config.get("INCLUDE_ATTRIBUTES", "False") + "\n")
        f.write("\n")
        f.write("# Limits\n")
        f.write("LLM_TIMEOUT=" + config.get("LLM_TIMEOUT", "60") + "\n")


def show_status():
    """Показывает текущий статус"""
    config = read_env()
    print("\n" + "="*60)
    print("ТЕКУЩИЙ СТАТУС")
    print("="*60)
    print(f"Сайт: {config.get('WOO_URL', 'Не указан')}")
    print(f"Модель LLM: {config.get('LLM_MODEL', 'Не указана')}")
    print(f"Fallback модели: {config.get('LLM_FALLBACK_MODELS', '(не заданы)')}")
    print("Новых товаров за запуск: 150 (фиксировано)")
    print("Сортировка: по дате добавления, сначала свежие")
    print(f"Таймаут LLM: {config.get('LLM_TIMEOUT', '60')} сек")
    print(f"SEO плагин: {config.get('SEO_PLUGIN', 'yoast')}")
    print(f"Задержка между запросами: {config.get('REQUEST_DELAY_SECONDS', '1')} сек")
    print(f"Dry Run: {'ДА' if config.get('DRY_RUN') == 'True' else 'НЕТ'}")
    print(f"Файл экспорта: {config.get('EXPORT_FILE', 'seo_export.json')}")
    
    # Проверяем SQLite
    if os.path.exists("state.db"):
        import sqlite3
        try:
            conn = sqlite3.connect("state.db")
            cursor = conn.cursor()
            cursor.execute("SELECT status, COUNT(*) FROM processed_products GROUP BY status")
            stats = {row[0]: row[1] for row in cursor.fetchall()}
            conn.close()
            total = sum(stats.values())
            print(f"📊 SQLite: {total} товаров обработано ранее")
            for status, count in stats.items():
                print(f"   - {status}: {count}")
        except Exception as e:
            print(f"SQLite: ошибка чтения ({e})")
    else:
        print("📊 SQLite: нет данных (state.db не найден)")

    # Проверяем файл экспорта
    export_file = config.get("EXPORT_FILE", "seo_export.json")
    if os.path.exists(export_file):
        import json
        with open(export_file, "r", encoding="utf-8") as f:
            data = json.load(f)
            total = data.get("total_products", 0)
            approved = sum(1 for p in data.get("products", []) if p.get("approved"))
            print(f"📋 В файле {export_file}: {total} товаров, {approved} утверждено")
    else:
        print(f"📋 Файл {export_file} не найден")
    print("="*60)


def edit_setting():
    """Редактирование настройки"""
    config = read_env()
    
    print("\n" + "="*60)
    print("НАСТРОЙКИ")
    print("="*60)
    
    settings = [
        ("LLM_TIMEOUT", "Таймаут LLM (сек)", "60"),
        ("LLM_FALLBACK_MODELS", "Fallback модели LLM (через запятую)", ""),
        ("DRY_RUN", "Dry Run (True/False)", "True"),
        ("AUTO_APPROVE", "Авто-подтверждение (True/False)", "False"),
        ("SEO_PLUGIN", "SEO плагин (yoast/rankmath/both)", "yoast"),
        ("REQUEST_DELAY_SECONDS", "Задержка между запросами (сек)", "1"),
        ("CATEGORY_ID", "ID категории (пусто = все)", ""),
        ("PRODUCT_STATUS", "Статус товаров", "publish"),
        ("MODIFIED_AFTER", "Дата ISO (пусто = все)", ""),
        ("INCLUDE_ATTRIBUTES", "Атрибуты (True/False)", "False"),
    ]
    
    for i, (key, desc, default) in enumerate(settings, 1):
        current = config.get(key, default)
        print(f"{i}. {desc}: [{current}]")
    
    print(f"\n0. Назад")
    print("-"*60)
    
    try:
        choice = input("Выберите настройку для редактирования: ").strip()
        if choice == "0":
            return
        
        idx = int(choice) - 1
        if 0 <= idx < len(settings):
            key, desc, default = settings[idx]
            current = config.get(key, default)
            print(f"\n{desc}")
            print(f"Текущее: {current}")
            new_value = input("Новое значение (Enter = без изменений): ").strip()
            if new_value:
                config[key] = new_value
                write_env(config)
                print(f"✅ {key} обновлено!")
    except (ValueError, IndexError):
        print("❌ Неверный выбор")


def run_get():
    """Запуск get_seo.py (генерация + авто-импорт)"""
    print("\n" + "="*60)
    print("ПОЛУЧИТЬ И ОТПРАВИТЬ ДАННЫЕ")
    print("="*60)
    print("Запуск get_seo.py...")
    print("-"*60)
    
    result = subprocess.run(
        [sys.executable, "get_seo.py"],
        cwd=os.path.dirname(os.path.abspath(__file__)),
        capture_output=False
    )
    
    if result.returncode == 0:
        print("\nГотово! Данные обработаны и отправлены на сайт.")
        print("Итог смотрите в выводе get_seo.py и логах get_seo.log / send_seo.log")
    else:
        print(f"\nОшибка! Код выхода: {result.returncode}")


def view_logs():
    """Просмотр логов"""
    print("\n" + "="*60)
    print("ПРОСМОТР ЛОГОВ")
    print("="*60)
    
    logs = {
        "1": ("get_seo.log", "Получение данных"),
        "2": ("send_seo.log", "Отправка данных"),
        "3": ("seo_updater.log", "Основной лог"),
    }
    
    for key, (file, desc) in logs.items():
        exists = "[OK]" if os.path.exists(file) else "[НЕТ]"
        print(f"{key}. {exists} {desc} ({file})")
    
    print("\n0. Назад")
    print("-"*60)
    
    try:
        choice = input("Выберите лог для просмотра: ").strip()
        if choice == "0":
            return
        
        if choice in logs:
            file, desc = logs[choice]
            if os.path.exists(file):
                print(f"\n--- {desc} ({file}) ---")
                with open(file, "r", encoding="utf-8") as f:
                    # Показываем последние 50 строк
                    lines = f.readlines()
                    for line in lines[-50:]:
                        print(line.rstrip())
                print("--- Конец лога ---")
            else:
                print(f"Файл {file} не найден")
    except ValueError:
        print("Неверный выбор")


def reset_state():
    """Сброс состояния SQLite"""
    print("\n" + "="*60)
    print("СБРОС СОСТОЯНИЯ (SQLite)")
    print("="*60)
    
    if not os.path.exists("state.db"):
        print("База данных state.db не найдена")
        return
    
    import sqlite3
    try:
        conn = sqlite3.connect("state.db")
        cursor = conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM processed_products")
        count = cursor.fetchone()[0]
        
        print(f"В базе данных {count} записей")
        print("\nВНИМАНИЕ: Это действие удалит все записи о обработанных товарах!")
        print("После сброса все товары будут обрабатываться заново.")
        confirm = input("Продолжить? (да/нет): ").strip().lower()
        
        if confirm == "да":
            cursor.execute("DELETE FROM processed_products")
            conn.commit()
            print("✅ База данных очищена!")
        else:
            print("Отменено")
        conn.close()
    except Exception as e:
        print(f"Ошибка: {e}")


def main_menu():
    """Главное меню"""
    while True:
        print("\n" + "="*60)
        print("SEO UPDATER - Админка")
        print("="*60)
        print("1. Показать статус")
        print("2. Настройки")
        print("3. Получить и отправить данные")
        print("4. Просмотр логов")
        print("5. Сбросить состояние (SQLite)")
        print("0. Выход")
        print("="*60)
        
        try:
            choice = input("Выбор: ").strip()
            
            if choice == "0":
                print("До свидания!")
                break
            elif choice == "1":
                show_status()
            elif choice == "2":
                edit_setting()
            elif choice == "3":
                run_get()
            elif choice == "4":
                view_logs()
            elif choice == "5":
                reset_state()
            else:
                print("Неверный выбор")
        except KeyboardInterrupt:
            print("\n\nДо свидания!")
            break
        except Exception as e:
            print(f"Ошибка: {e}")


if __name__ == "__main__":
    main_menu()
