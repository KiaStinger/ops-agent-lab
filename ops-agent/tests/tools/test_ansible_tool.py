"""
=======================================================
Тесты для AnsibleTool (tools/ansible_tool.py)
=======================================================

Тестируем все действия Ansible Tool:
- ensure_directories: создание структуры каталогов
- run_playbook: запуск playbook (успех и ошибка)
- generate_playbook: генерация из описания
- list_inventory: просмотр inventory
- add_host: добавление хоста
- check_mode: dry-run

Используем tmp_path фикстуру для изолированной файловой системы.
ansible_runner мокается через sys.modules (модуль может быть не установлен).
"""

import os
import sys
import yaml
import pytest
from unittest.mock import patch, MagicMock


# Создаём мок модуля ansible_runner и регистрируем его в sys.modules.
# Это нужно, потому что ansible_runner может быть не установлен,
# а код делает import ansible_runner внутри методов.
_mock_ansible_runner = MagicMock()
sys.modules.setdefault("ansible_runner", _mock_ansible_runner)


class TestAnsibleDirectories:
    """Тесты создания структуры каталогов."""

    def test_ensure_directories(self, ansible_tool):
        """
        Проверяем, что при инициализации создаются
        необходимые каталоги: project, inventory, env, artifacts.
        """
        base = ansible_tool.private_data_dir
        assert os.path.isdir(os.path.join(base, "project"))
        assert os.path.isdir(os.path.join(base, "inventory"))
        assert os.path.isdir(os.path.join(base, "env"))
        assert os.path.isdir(os.path.join(base, "artifacts"))


class TestAnsibleRunPlaybook:
    """Тесты запуска playbook."""

    def test_run_playbook_success(self, ansible_tool):
        """
        Успешный запуск playbook: status='successful', rc=0.
        Проверяем, что в результате есть статус и статистика.
        """
        # Настраиваем мок ansible_runner.run.
        mock_result = MagicMock()
        mock_result.status = "successful"
        mock_result.rc = 0
        mock_result.stats = {
            "web1.example.com": {
                "ok": 5,
                "changed": 2,
                "failures": 0,
                "skipped": 1,
            }
        }

        with patch.dict(sys.modules, {"ansible_runner": MagicMock(run=MagicMock(return_value=mock_result))}):
            result = ansible_tool.execute(
                action="run_playbook",
                playbook_name="deploy.yml",
            )

        assert "successful" in result
        assert "ok=5" in result
        assert "changed=2" in result

    def test_run_playbook_failure(self, ansible_tool):
        """
        Неудачный запуск playbook: status='failed'.
        Проверяем, что ошибки из events отображаются.
        """
        mock_result = MagicMock()
        mock_result.status = "failed"
        mock_result.rc = 2
        mock_result.stats = {
            "web1.example.com": {
                "ok": 2,
                "changed": 0,
                "failures": 1,
                "skipped": 0,
            }
        }
        mock_result.events = [
            {
                "event": "runner_on_failed",
                "event_data": {
                    "task": "Install nginx",
                    "host": "web1.example.com",
                    "res": {"msg": "Package not found"},
                },
            }
        ]

        with patch.dict(sys.modules, {"ansible_runner": MagicMock(run=MagicMock(return_value=mock_result))}):
            result = ansible_tool.execute(
                action="run_playbook",
                playbook_name="deploy.yml",
            )

        assert "failed" in result
        assert "ОШИБКА" in result
        assert "Package not found" in result

    def test_run_playbook_missing_name(self, ansible_tool):
        """Запуск без имени playbook — должна быть ошибка."""
        result = ansible_tool.execute(action="run_playbook")
        assert "Ошибка" in result


class TestAnsibleGeneratePlaybook:
    """Тесты генерации playbook из описания."""

    def test_generate_playbook_install(self, ansible_tool):
        """
        Описание 'установить nginx' → должен появиться модуль apt.
        Проверяем, что в сгенерированном YAML есть apt.
        """
        result = ansible_tool.execute(
            action="generate_playbook",
            tasks_description="установить nginx",
            playbook_name="install_nginx.yml",
        )

        assert "Playbook" in result

        # Читаем сгенерированный файл и проверяем содержимое.
        playbook_path = os.path.join(
            ansible_tool.private_data_dir, "project", "install_nginx.yml"
        )
        with open(playbook_path, "r") as f:
            content = yaml.safe_load(f)

        # Ищем задачу с модулем apt.
        tasks = content[0]["tasks"]
        apt_tasks = [t for t in tasks if "apt" in t]
        assert len(apt_tasks) > 0, "Не найдена задача с модулем apt"

    def test_generate_playbook_start(self, ansible_tool):
        """
        Описание 'запустить nginx' → должен появиться модуль service.
        """
        result = ansible_tool.execute(
            action="generate_playbook",
            tasks_description="запустить nginx",
            playbook_name="start_nginx.yml",
        )

        playbook_path = os.path.join(
            ansible_tool.private_data_dir, "project", "start_nginx.yml"
        )
        with open(playbook_path, "r") as f:
            content = yaml.safe_load(f)

        tasks = content[0]["tasks"]
        service_tasks = [t for t in tasks if "service" in t]
        assert len(service_tasks) > 0, "Не найдена задача с модулем service"

    def test_generate_playbook_shell(self, ansible_tool):
        """
        Нераспознанное описание → должен появиться модуль shell.
        """
        result = ansible_tool.execute(
            action="generate_playbook",
            tasks_description="перезагрузить сервер",
            playbook_name="reboot.yml",
        )

        playbook_path = os.path.join(
            ansible_tool.private_data_dir, "project", "reboot.yml"
        )
        with open(playbook_path, "r") as f:
            content = yaml.safe_load(f)

        tasks = content[0]["tasks"]
        shell_tasks = [t for t in tasks if "shell" in t]
        assert len(shell_tasks) > 0, "Не найдена задача с модулем shell"


class TestAnsibleInventory:
    """Тесты управления inventory."""

    def test_list_inventory(self, ansible_tool):
        """
        Создаём sample YAML inventory и проверяем,
        что list_inventory возвращает его содержимое.
        """
        # Записываем тестовый inventory.
        sample_inventory = {
            "all": {
                "children": {
                    "webservers": {
                        "hosts": {
                            "web1.example.com": {"ansible_user": "admin"},
                        }
                    }
                }
            }
        }

        # Убеждаемся, что директория inventory существует.
        os.makedirs(os.path.dirname(ansible_tool.inventory_path), exist_ok=True)

        with open(ansible_tool.inventory_path, "w") as f:
            yaml.dump(sample_inventory, f)

        result = ansible_tool.execute(action="list_inventory")

        assert "web1.example.com" in result

    def test_list_inventory_not_found(self, ansible_tool, tmp_path):
        """
        Inventory файл не существует — должно быть сообщение 'не найден'.
        """
        # Перезаписываем путь на несуществующий файл.
        ansible_tool.inventory_path = str(tmp_path / "nonexistent" / "hosts.yml")

        result = ansible_tool.execute(action="list_inventory")

        assert "не найден" in result

    def test_add_host(self, ansible_tool):
        """
        Добавляем хост в inventory, читаем файл и проверяем содержимое.
        """
        result = ansible_tool.execute(
            action="add_host",
            hostname="web2.example.com",
            group="webservers",
            ansible_user="deploy",
        )

        assert "добавлен" in result

        # Читаем inventory и проверяем, что хост добавлен.
        with open(ansible_tool.inventory_path, "r") as f:
            inventory = yaml.safe_load(f)

        hosts = inventory["all"]["children"]["webservers"]["hosts"]
        assert "web2.example.com" in hosts
        assert hosts["web2.example.com"]["ansible_user"] == "deploy"


class TestAnsibleCheckMode:
    """Тесты dry-run (check mode)."""

    def test_check_mode(self, ansible_tool):
        """
        Проверяем, что check_mode передаёт cmdline='--check' в ansible_runner.
        """
        mock_result = MagicMock()
        mock_result.status = "successful"
        mock_result.stats = {}

        mock_runner = MagicMock()
        mock_runner.run.return_value = mock_result

        with patch.dict(sys.modules, {"ansible_runner": mock_runner}):
            result = ansible_tool.execute(
                action="check_mode",
                playbook_name="deploy.yml",
            )

        # Проверяем, что ansible_runner.run вызван с cmdline="--check".
        mock_runner.run.assert_called_once()
        call_kwargs = mock_runner.run.call_args
        assert call_kwargs.kwargs.get("cmdline") == "--check"
