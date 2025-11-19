#!/usr/bin/env python3
# DF_SKUP tg — поддержка таргетов по username и по id (например -4990981156)
# Требования: Python 3.9+, telethon, rich
# pip install telethon rich

import asyncio
import json
import os
import re
import time
from pathlib import Path
from typing import Optional, Union

from telethon import TelegramClient
from telethon.errors import SessionPasswordNeededError
from telethon.tl.types import PeerChannel, PeerUser, PeerChat
from rich.console import Console
from rich.prompt import Prompt
from rich.table import Table
from rich.panel import Panel

console = Console()
CONFIG_PATH = Path("config.json")

DEFAULT_CONFIG = {
    "accounts": [],  # {"label": "...", "api_id": 12345, "api_hash": "xxx"}
    "active_account": None,
    "target_chats": [],  # list of strings (username or id)
    "source": "",  # https://t.me/channel/123
    "delay_between": 5,
    "delay_cycle": 60
}

SOURCE_RE = re.compile(r"(?:https?://)?(?:t\.me/)?(?P<channel>[\w\d_]+)/?(?P<msgid>\d+)?$")
INT_RE = re.compile(r"^-?\d+$")

# ---------- utils ----------
def clear_console():
    os.system('cls' if os.name == 'nt' else 'clear')

def load_config():
    if CONFIG_PATH.exists():
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            console.print("[red]Ошибка чтения config.json — загружены настройки по умолчанию.[/red]")
            cfg = DEFAULT_CONFIG.copy()
    else:
        cfg = DEFAULT_CONFIG.copy()
    for k, v in DEFAULT_CONFIG.items():
        if k not in cfg:
            cfg[k] = v
    return cfg

def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)

def parse_source(input_str: str):
    m = SOURCE_RE.search(input_str.strip())
    if not m:
        return None, None
    channel = m.group("channel")
    mid = m.group("msgid")
    return channel, int(mid) if mid else None

def normalize_target_input(s: str) -> str:
    s = s.strip()
    # accept t.me links and @usernames
    if s.startswith("https://") or s.startswith("http://"):
        # try to extract after t.me/
        m = re.search(r"(?:t\.me/)(.+)$", s)
        if m:
            return m.group(1).strip()
        return s
    if s.startswith("t.me/"):
        return s[5:].strip()
    if s.startswith("@"):
        return s[1:].strip()
    return s

# ---------- Telethon helpers ----------
async def ensure_logged_in(session_name: str, api_id: int, api_hash: str) -> TelegramClient:
    client = TelegramClient(session_name, api_id, api_hash)
    await client.connect()
    if not await client.is_user_authorized():
        console.print("[yellow]Авторизация: будет отправлен код на номер. Следуйте инструкциям.[/yellow]")
        try:
            await client.start()
        except SessionPasswordNeededError:
            pwd = Prompt.ask("Введите двухэтапный пароль (если установлен)")
            await client.sign_in(password=pwd)
    return client

async def resolve_target_entity(client: TelegramClient, target: Union[str, int]):
    """
    Попытаться получить entity для target.
    target может быть:
      - username (str)
      - numeric id (int or str like -4990981156)
    Возвращает entity или выбрасывает Exception с понятной причиной.
    """
    # если строка — попробуем распознать
    if isinstance(target, str):
        t = normalize_target_input(target)
        # если это числовая строка — преобразуем в int и идём в ветку ниже
        if INT_RE.match(t):
            target = int(t)
        else:
            # try username / channel name
            try:
                return await client.get_entity(t)
            except Exception as e:
                # более дружелюбная подсказка
                raise RuntimeError(f"Не удалось найти юзернейм/имя '{t}'. Убедитесь, что аккаунт под которым работает скрипт имеет доступ к этому чату/каналу, или укажите id.") from e

    # если здесь target — int
    if isinstance(target, int):
        # Telethon иногда требует работать с положительным id без префиксов,
        # но у нас может быть значение вида -100XXXXXXXXX (Bot API style).
        # Попробуем несколько способов:
        tried_errors = []
        # 1) напрямую get_entity(int)
        try:
            return await client.get_entity(target)
        except Exception as e1:
            tried_errors.append(("direct get_entity", str(e1)))
        # 2) если отрицательное и начинается с -100..., попробуем убрать префикс -100
        try:
            if target < 0:
                maybe = abs(target)
                return await client.get_entity(maybe)
        except Exception as e2:
            tried_errors.append(("abs id get_entity", str(e2)))
        # 3) попробовать через PeerChannel/PeerChat (иногда помогает)
        try:
            # PeerChannel expects positive channel id (without -100)
            pid = abs(target)
            return await client.get_entity(PeerChannel(pid))
        except Exception as e3:
            tried_errors.append(("PeerChannel", str(e3)))
        # Все попытки неуспешны — выдаём информативную ошибку.
        msg = "Не удалось разрешить цель по id. Попытки:\n" + "\n".join(f"- {k}: {v}" for k, v in tried_errors)
        msg += "\n\nРешения: убедитесь, что под этим аккаунтом вы видите/подписаны на цель; попробуйте использовать username вместо id."
        raise RuntimeError(msg)

async def forward_message(client: TelegramClient, source_channel: str, msg_id: int, target_raw: str):
    # resolve source
    # source_channel — username (without @) or link part
    try:
        source_entity = await client.get_entity(source_channel)
    except Exception as e:
        raise RuntimeError(f"Не удалось получить источник '{source_channel}': {e}")

    # resolve target (accepts username or id)
    target_input = normalize_target_input(target_raw)
    # if digits -> int
    if INT_RE.match(target_input):
        target_val = int(target_input)
    else:
        target_val = target_input

    try:
        target_entity = await resolve_target_entity(client, target_val)
    except Exception as e:
        raise RuntimeError(f"Не удалось разрешить цель '{target_raw}': {e}")

    # forward
    await client.forward_messages(target_entity, msg_id, source_entity)

def title_panel():
    clear_console()
    console.print(Panel("[bold green]▓█████▄   █████▒ ██████  ██ ▄█▀ █    ██  ██▓███  \n▒██▀ ██▌▓██   ▒▒██    ▒  ██▄█▒  ██  ▓██▒▓██░  ██▒\n░██   █▌▒████ ░░ ▓██▄   ▓███▄░ ▓██  ▒██░▓██░ ██▓▒\n░▓█▄   ▌░▓█▒  ░  ▒   ██▒▓██ █▄ ▓▓█  ░██░▒██▄█▓▒ ▒\n░▒████▓ ░▒█░   ▒██████▒▒▒██▒ █▄▒▒█████▓ ▒██▒ ░  ░\n ▒▒▓  ▒  ▒ ░   ▒ ▒▓▒ ▒ ░▒ ▒▒ ▓▒░▒▓▒ ▒ ▒ ▒▓▒░ ░  ░\n ░ ▒  ▒  ░     ░ ░▒  ░ ░░ ░▒ ▒░░░▒░ ░ ░ ░▒ ░     \n ░ ░  ░  ░ ░   ░  ░  ░  ░ ░░ ░  ░░░ ░ ░ ░░       \n   ░                 ░  ░  ░      ░              \n ░                                               \n - t.me/DF_SKUP[/bold green]", expand=False))


def show_main_menu(cfg):
    title_panel()
    console.print("1) Начать рассылку")
    console.print("2) Настройки")
    console.print("3) Аккаунты")
    console.print("4) Выход")

def show_settings_menu(cfg):
    title_panel()
    console.print("[bold]Текущие настройки:[/bold]")
    console.print(f"- Источник: {cfg.get('source') or '[не задано]'}")
    console.print(f"- Таргеты: {', '.join(cfg.get('target_chats') or ['[нет]'])}")
    console.print(f"- Задержка между сообщениями: {cfg.get('delay_between')} сек")
    console.print(f"- Задержка между циклами: {cfg.get('delay_cycle')} сек")
    console.print("\n1) Изменить источник")
    console.print("2) Редактировать таргеты")
    console.print("3) Изменить задержки")
    console.print("4) Назад")

def accounts_menu(cfg):
    title_panel()
    table = Table(show_header=True)
    table.add_column("№")
    table.add_column("Метка")
    table.add_column("API ID")
    table.add_column("Активен")
    for i, acc in enumerate(cfg["accounts"]):
        act = "✓" if cfg.get("active_account") == i else ""
        table.add_row(str(i), acc.get("label", ""), str(acc.get("api_id", "")), act)
    console.print(table)
    console.print("a) Добавить аккаунт")
    console.print("d) Удалить аккаунт")
    console.print("s) Выбрать активный")
    console.print("b) Назад")

# ---------- Main send loop ----------
async def run_send_loop(cfg):
    if not cfg.get("accounts"):
        console.print("[red]Нет аккаунтов — добавьте в разделе 'Аккаунты'.[/red]")
        return
    if cfg.get("active_account") is None:
        console.print("[red]Активный аккаунт не выбран.[/red]")
        return

    acc = cfg["accounts"][cfg["active_account"]]
    api_id, api_hash = acc["api_id"], acc["api_hash"]
    session_name = f"session_{cfg['active_account']}"
    ch, msgid = parse_source(cfg.get("source", ""))
    if not ch or not msgid:
        console.print("[red]Источник задан неверно. Используй формат https://t.me/channel/123[/red]")
        return
    if not cfg.get("target_chats"):
        console.print("[red]Список целевых чатов пуст.[/red]")
        return

    console.print(f"[green]Подключаемся под аккаунтом '{acc.get('label')}'...[/green]")
    client = await ensure_logged_in(session_name, api_id, api_hash)
    console.print("[green]Успешно подключено. Начинаю рассылку... (Ctrl+C для остановки)[/green]")

    try:
        while True:
            for target in cfg["target_chats"]:
                try:
                    await forward_message(client, ch, msgid, target)
                    console.print(f"[green]Отправлено в {target}[/green]")
                except Exception as e:
                    console.print(f"[red]Ошибка при отправке в {target}: {e}[/red]")
                time.sleep(float(cfg.get("delay_between", 5)))
            console.print(f"[blue]Цикл завершён. Ожидание {cfg.get('delay_cycle', 60)} сек.[/blue]")
            time.sleep(float(cfg.get("delay_cycle", 60)))
    except KeyboardInterrupt:
        console.print("\n[yellow]Рассылка остановлена пользователем.[/yellow]")
    finally:
        await client.disconnect()

# ---------- Main ----------
async def main():
    cfg = load_config()

    while True:
        show_main_menu(cfg)
        choice = Prompt.ask("Выберите пункт", choices=["1", "2", "3", "4"], default="1")
        if choice == "1":
            clear_console()
            await run_send_loop(cfg)
            save_config(cfg)
        elif choice == "2":
            while True:
                show_settings_menu(cfg)
                s = Prompt.ask("Пункт", choices=["1", "2", "3", "4"], default="4")
                if s == "1":
                    clear_console()
                    src = Prompt.ask("Введите источник (например: https://t.me/channel/123)")
                    ch, mid = parse_source(src)
                    if not ch:
                        console.print("[red]Неверный формат источника.[/red]")
                        continue
                    cfg["source"] = src
                    save_config(cfg)
                elif s == "2":
                    clear_console()
                    console.print("Текущие таргеты:", ", ".join(cfg.get("target_chats") or []))
                    new = Prompt.ask("Введите таргеты через запятую (можно username или id, например @user, user, -4990981156)", default=",".join(cfg.get("target_chats") or []))
                    arr = [x.strip() for x in new.split(",") if x.strip()]
                    cfg["target_chats"] = arr
                    save_config(cfg)
                elif s == "3":
                    clear_console()
                    db = Prompt.ask("Задержка между сообщениями (сек)", default=str(cfg.get("delay_between")))
                    dc = Prompt.ask("Задержка между циклами (сек)", default=str(cfg.get("delay_cycle")))
                    try:
                        cfg["delay_between"] = float(db)
                        cfg["delay_cycle"] = float(dc)
                        save_config(cfg)
                    except ValueError:
                        console.print("[red]Неправильный формат числа.[/red]")
                else:
                    break
        elif choice == "3":
            while True:
                accounts_menu(cfg)
                a = Prompt.ask("Выберите", choices=["a", "d", "s", "b"], default="b")
                if a == "a":
                    clear_console()
                    label = Prompt.ask("Метка аккаунта (например 'work')", default="")
                    api_id_str = Prompt.ask("API ID (число)")
                    api_hash = Prompt.ask("API HASH")
                    try:
                        api_id = int(api_id_str)
                    except ValueError:
                        console.print("[red]API ID должен быть числом.[/red]")
                        continue
                    cfg["accounts"].append({"label": label, "api_id": api_id, "api_hash": api_hash})
                    if cfg.get("active_account") is None:
                        cfg["active_account"] = len(cfg["accounts"]) - 1
                    save_config(cfg)
                elif a == "d":
                    clear_console()
                    idx = Prompt.ask("Номер аккаунта для удаления (или пусто отмена)", default="")
                    if idx.isdigit():
                        i = int(idx)
                        if 0 <= i < len(cfg["accounts"]):
                            del cfg["accounts"][i]
                            if cfg.get("active_account") == i:
                                cfg["active_account"] = None
                            elif cfg.get("active_account", 0) > i:
                                cfg["active_account"] -= 1
                            save_config(cfg)
                elif a == "s":
                    clear_console()
                    idx = Prompt.ask("Номер аккаунта для активации", default="")
                    if idx.isdigit() and 0 <= int(idx) < len(cfg["accounts"]):
                        cfg["active_account"] = int(idx)
                        save_config(cfg)
                else:
                    break
        else:
            clear_console()
            console.print("[green]Выход...[/green]")
            break

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        console.print("\n[red]Прервано пользователем.[/red]")
