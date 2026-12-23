"""
Ansible Tool — configuration management via ansible-runner.

Runs existing playbooks, generates simple playbooks from natural-language task
descriptions, manages the host inventory, and supports check (dry-run) mode.
"""

from __future__ import annotations

import os
import json
import yaml
from typing import Optional
from enum import Enum

from pydantic import BaseModel, Field
from rich.console import Console

from tools.base import BaseTool

console = Console()


class AnsibleAction(str, Enum):
    """Доступные действия с Ansible."""
    RUN_PLAYBOOK = "run_playbook"         # запустить playbook
    GENERATE_PLAYBOOK = "generate_playbook"  # сгенерировать playbook
    LIST_INVENTORY = "list_inventory"      # показать inventory
    ADD_HOST = "add_host"                  # добавить хост в inventory
    CHECK_MODE = "check_mode"             # dry-run (проверка без изменений)


class AnsibleParameters(BaseModel):
    """Параметры для Ansible Tool."""

    action: AnsibleAction
    playbook_name: Optional[str] = Field(default=None, description="Playbook filename in ansible_data/project/")
    target_hosts: Optional[str] = Field(default=None, description="Inventory host group, e.g. 'webservers'")
    tasks_description: Optional[str] = Field(default=None, description="Task description for playbook generation")
    become: Optional[bool] = Field(default=True, description="Use sudo (default: true)")
    hostname: Optional[str] = Field(default=None, description="Hostname or IP for add_host")
    group: Optional[str] = Field(default="all", description="Inventory group for add_host (default: all)")
    ansible_user: Optional[str] = Field(default=None, description="SSH username")
    ansible_port: Optional[int] = Field(default=22, description="SSH port (default: 22)")
    extra_vars: Optional[dict] = Field(default=None, description="Extra playbook variables dict")


class AnsibleTool(BaseTool):
    """
    Инструмент для управления конфигурацией через Ansible.
    """

    name = "ansible"
    description = "Configuration management via Ansible: run playbooks, generate playbooks from descriptions, manage host inventory."
    parameters_model = AnsibleParameters

    def __init__(self, config: dict):
        """
        Args:
            config: секция "ansible" из config.yaml
        """
        # Базовая директория для Ansible-данных.
        # ansible-runner ожидает определённую структуру внутри.
        self.private_data_dir = os.path.abspath(
            config.get("private_data_dir", "./ansible_data")
        )
        self.inventory_path = config.get(
            "inventory",
            os.path.join(self.private_data_dir, "inventory", "hosts.yml")
        )

        # Создаём структуру каталогов, если не существует.
        self._ensure_directories()

    def _ensure_directories(self):
        """
        Создать необходимую структуру каталогов для ansible-runner.

        ansible-runner требует:
        - project/   — здесь лежат playbooks
        - inventory/  — здесь inventory
        - env/        — настройки окружения
        - artifacts/  — результаты запусков
        """
        dirs = [
            os.path.join(self.private_data_dir, "project"),
            os.path.join(self.private_data_dir, "inventory"),
            os.path.join(self.private_data_dir, "env"),
            os.path.join(self.private_data_dir, "artifacts"),
        ]
        for d in dirs:
            os.makedirs(d, exist_ok=True)

    def execute(self, **kwargs) -> str:
        """Диспетчеризация по action."""
        params = AnsibleParameters(**kwargs)

        handlers = {
            AnsibleAction.RUN_PLAYBOOK: self._run_playbook,
            AnsibleAction.GENERATE_PLAYBOOK: self._generate_playbook,
            AnsibleAction.LIST_INVENTORY: self._list_inventory,
            AnsibleAction.ADD_HOST: self._add_host,
            AnsibleAction.CHECK_MODE: self._check_mode,
        }

        return handlers[params.action](params)

    def _run_playbook(self, params: AnsibleParameters) -> str:
        """
        Запустить Ansible playbook.

        ansible_runner.run() — основная функция.
        Она:
        1. Читает playbook из project/
        2. Читает inventory
        3. Подключается к серверам по SSH
        4. Выполняет задачи
        5. Возвращает структурированный результат
        """
        if not params.playbook_name:
            return "Ошибка: playbook_name обязателен"

        try:
            import ansible_runner

            # Подготавливаем extra_vars, если заданы.
            # extra_vars — переменные, которые переопределяют
            # значения в playbook (высший приоритет).
            extravars = params.extra_vars or {}

            # Запуск playbook.
            # private_data_dir — корневая директория с project/, inventory/
            # playbook — имя файла внутри project/
            result = ansible_runner.run(
                private_data_dir=self.private_data_dir,
                playbook=params.playbook_name,
                inventory=self.inventory_path,
                extravars=extravars,
            )

            # result.status: 'successful', 'failed', 'timeout'
            # result.stats: {'ok': N, 'changed': N, 'failures': N, ...}
            stats = result.stats or {}

            output = (
                f"Playbook: {params.playbook_name}\n"
                f"Статус: {result.status}\n"
                f"RC (return code): {result.rc}\n"
                f"Статистика:\n"
            )

            # Форматируем статистику по хостам.
            for host, data in stats.items():
                output += (
                    f"  {host}:\n"
                    f"    ok={data.get('ok', 0)} "
                    f"changed={data.get('changed', 0)} "
                    f"failures={data.get('failures', 0)} "
                    f"skipped={data.get('skipped', 0)}\n"
                )

            # Если есть ошибки — показываем детали.
            if result.status == "failed":
                # Получаем события с ошибками.
                for event in result.events:
                    if event.get("event") == "runner_on_failed":
                        task = event.get("event_data", {}).get("task", "?")
                        host = event.get("event_data", {}).get("host", "?")
                        res = event.get("event_data", {}).get("res", {})
                        msg = res.get("msg", "неизвестная ошибка")
                        output += f"\nОШИБКА на {host} в задаче '{task}': {msg}"

            return output

        except ImportError:
            return (
                "ansible-runner не установлен! "
                "Установи: pip install ansible-runner"
            )
        except Exception as e:
            return f"Ошибка запуска playbook: {str(e)}"

    def _generate_playbook(self, params: AnsibleParameters) -> str:
        """
        Сгенерировать Ansible playbook по описанию.

        Создаёт YAML-файл playbook в ansible_data/project/.
        Генерация упрощённая — для сложных playbooks Claude
        может вызвать этот tool несколько раз или дополнить вручную.
        """
        if not params.tasks_description:
            return "Ошибка: tasks_description обязателен для генерации"

        hosts = params.target_hosts or "all"
        playbook_name = params.playbook_name or "generated_playbook.yml"

        # Базовая структура playbook.
        playbook = [
            {
                "name": f"Playbook: {params.tasks_description[:50]}",
                "hosts": hosts,
                "become": params.become,
                "vars": params.extra_vars or {},
                "tasks": self._parse_tasks_description(params.tasks_description),
            }
        ]

        # Сохраняем в файл.
        playbook_path = os.path.join(
            self.private_data_dir, "project", playbook_name
        )

        # yaml.dump() — сериализация Python-объекта в YAML-строку.
        # default_flow_style=False — человекочитаемый формат (не inline).
        # allow_unicode=True — поддержка кириллицы.
        playbook_yaml = yaml.dump(
            playbook,
            default_flow_style=False,
            allow_unicode=True,
            sort_keys=False
        )

        with open(playbook_path, "w", encoding="utf-8") as f:
            f.write(playbook_yaml)

        return (
            f"Playbook сгенерирован: {playbook_name}\n"
            f"Путь: {playbook_path}\n"
            f"Содержимое:\n```yaml\n{playbook_yaml}```\n"
            f"Для запуска используй action=run_playbook"
        )

    def _parse_tasks_description(self, description: str) -> list[dict]:
        """
        Преобразовать текстовое описание задач в Ansible tasks.

        Простой парсер — распознаёт ключевые слова:
        - "установить/install" → модуль apt/yum
        - "скопировать/copy" → модуль copy
        - "запустить/start" → модуль service
        - "создать/create" → модуль file

        Для сложных задач Claude может передать точное описание,
        и мы создадим shell-задачу.
        """
        tasks = []
        # Разбиваем описание на части (по запятой или "и").
        parts = description.replace(" и ", ", ").split(",")

        for part in parts:
            part = part.strip().lower()

            if any(kw in part for kw in ["установить", "install", "поставить"]):
                # Извлекаем имя пакета (последнее слово).
                package = part.split()[-1]
                tasks.append({
                    "name": f"Установить {package}",
                    "apt": {
                        "name": package,
                        "state": "present",
                        "update_cache": True,
                    }
                })

            elif any(kw in part for kw in ["запустить", "start", "включить"]):
                service_name = part.split()[-1]
                tasks.append({
                    "name": f"Запустить сервис {service_name}",
                    "service": {
                        "name": service_name,
                        "state": "started",
                        "enabled": True,
                    }
                })

            elif any(kw in part for kw in ["скопировать", "copy"]):
                tasks.append({
                    "name": f"Скопировать: {part}",
                    "copy": {
                        "src": "files/",
                        "dest": "/tmp/",
                    }
                })

            else:
                # Не распознано — создаём как shell-задачу.
                tasks.append({
                    "name": part.capitalize(),
                    "shell": f"echo 'TODO: {part}'",
                })

        return tasks or [{"name": "Placeholder task", "debug": {"msg": "TODO"}}]

    def _list_inventory(self, params: AnsibleParameters) -> str:
        """Показать текущий inventory."""
        if not os.path.exists(self.inventory_path):
            return (
                "Inventory файл не найден.\n"
                f"Ожидаемый путь: {self.inventory_path}\n"
                "Используй action=add_host для добавления хостов."
            )

        try:
            with open(self.inventory_path, "r") as f:
                inventory = yaml.safe_load(f)

            return (
                f"Inventory ({self.inventory_path}):\n"
                f"```yaml\n{yaml.dump(inventory, default_flow_style=False)}```"
            )
        except Exception as e:
            return f"Ошибка чтения inventory: {str(e)}"

    def _add_host(self, params: AnsibleParameters) -> str:
        """Добавить хост в inventory."""
        if not params.hostname:
            return "Ошибка: hostname обязателен"

        group = params.group or "all"

        # Читаем существующий inventory или создаём новый.
        if os.path.exists(self.inventory_path):
            with open(self.inventory_path, "r") as f:
                inventory = yaml.safe_load(f) or {}
        else:
            inventory = {}

        # Структура inventory:
        # all:
        #   children:
        #     webservers:
        #       hosts:
        #         web1.example.com:
        #           ansible_user: admin
        if "all" not in inventory:
            inventory["all"] = {"children": {}}

        children = inventory["all"].setdefault("children", {})

        if group not in children:
            children[group] = {"hosts": {}}

        hosts = children[group].setdefault("hosts", {})

        # Добавляем хост с его переменными.
        host_vars = {}
        if params.ansible_user:
            host_vars["ansible_user"] = params.ansible_user
        if params.ansible_port and params.ansible_port != 22:
            host_vars["ansible_port"] = params.ansible_port

        hosts[params.hostname] = host_vars or None

        # Сохраняем.
        with open(self.inventory_path, "w") as f:
            yaml.dump(inventory, f, default_flow_style=False)

        return (
            f"Хост '{params.hostname}' добавлен в группу '{group}'.\n"
            f"Inventory обновлён: {self.inventory_path}"
        )

    def _check_mode(self, params: AnsibleParameters) -> str:
        """
        Dry-run — проверка playbook без реальных изменений.

        Ansible --check mode выполняет все задачи, но НЕ применяет
        изменения. Показывает, ЧТО бы изменилось.
        Полезно для проверки перед реальным запуском.
        """
        if not params.playbook_name:
            return "Ошибка: playbook_name обязателен"

        try:
            import ansible_runner

            result = ansible_runner.run(
                private_data_dir=self.private_data_dir,
                playbook=params.playbook_name,
                inventory=self.inventory_path,
                extravars=params.extra_vars or {},
                cmdline="--check",  # ← ключевой параметр: dry-run
            )

            return (
                f"Check mode для '{params.playbook_name}':\n"
                f"Статус: {result.status}\n"
                f"Что бы изменилось: см. статистику\n"
                f"Stats: {json.dumps(result.stats or {}, indent=2)}"
            )
        except ImportError:
            return "ansible-runner не установлен!"
        except Exception as e:
            return f"Ошибка check mode: {str(e)}"
