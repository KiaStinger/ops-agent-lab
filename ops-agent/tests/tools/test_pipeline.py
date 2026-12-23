"""
=======================================================
Тесты для JenkinsPipelineTool (tools/pipeline.py)
=======================================================

Тестируем все действия Jenkins Pipeline Tool:
- create: создание и обновление pipeline jobs
- build: запуск билдов
- status: проверка статуса
- logs: получение логов
- list: список jobs
- генерация Jenkinsfile

Все тесты используют мок Jenkins-сервера (mock_jenkins_server),
чтобы не подключаться к реальному Jenkins.
"""

import pytest
from unittest.mock import MagicMock


class TestPipelineCreate:
    """Тесты создания Jenkins pipeline."""

    def test_create_new_job(self, jenkins_tool_with_mock, mock_jenkins_server):
        """
        Создание нового job: job_exists=False → create_job вызывается.
        Проверяем, что в результате есть слово 'создан'.
        """
        mock_jenkins_server.job_exists.return_value = False

        result = jenkins_tool_with_mock.execute(
            action="create",
            job_name="my-pipeline",
            git_repo="https://github.com/test/repo.git",
        )

        mock_jenkins_server.create_job.assert_called_once()
        assert "создан" in result

    def test_create_existing_job(self, jenkins_tool_with_mock, mock_jenkins_server):
        """
        Обновление существующего job: job_exists=True → reconfig_job вызывается.
        Проверяем, что в результате есть слово 'обновлён'.
        """
        mock_jenkins_server.job_exists.return_value = True

        result = jenkins_tool_with_mock.execute(
            action="create",
            job_name="my-pipeline",
        )

        mock_jenkins_server.reconfig_job.assert_called_once()
        assert "обновлён" in result

    def test_create_missing_name(self, jenkins_tool_with_mock):
        """Создание без имени — должна вернуться ошибка."""
        result = jenkins_tool_with_mock.execute(action="create")
        assert "Ошибка" in result


class TestPipelineBuild:
    """Тесты запуска билдов."""

    def test_build_job(self, jenkins_tool_with_mock, mock_jenkins_server):
        """
        Запуск билда: build_job возвращает queue_id=42.
        Проверяем, что Queue ID: 42 в результате.
        """
        mock_jenkins_server.build_job.return_value = 42

        result = jenkins_tool_with_mock.execute(
            action="build",
            job_name="my-pipeline",
        )

        assert "Queue ID: 42" in result


class TestPipelineStatus:
    """Тесты проверки статуса билдов."""

    def test_get_status(self, jenkins_tool_with_mock, mock_jenkins_server):
        """Получение статуса конкретного билда по номеру."""
        mock_jenkins_server.get_build_info.return_value = {
            "number": 5,
            "result": "SUCCESS",
            "duration": 120000,
            "url": "http://localhost:8080/job/test/5/",
        }

        result = jenkins_tool_with_mock.execute(
            action="status",
            job_name="my-pipeline",
            build_number=5,
        )

        assert "SUCCESS" in result
        assert "Build #: 5" in result

    def test_get_status_last_build(self, jenkins_tool_with_mock, mock_jenkins_server):
        """
        Получение статуса последнего билда (build_number не указан).
        Сначала вызывается get_job_info, потом get_build_info.
        """
        mock_jenkins_server.get_job_info.return_value = {
            "lastBuild": {"number": 10}
        }
        mock_jenkins_server.get_build_info.return_value = {
            "number": 10,
            "result": "FAILURE",
            "duration": 60000,
            "url": "http://localhost:8080/job/test/10/",
        }

        result = jenkins_tool_with_mock.execute(
            action="status",
            job_name="my-pipeline",
        )

        assert "FAILURE" in result
        assert "Build #: 10" in result


class TestPipelineLogs:
    """Тесты получения логов."""

    def test_get_logs(self, jenkins_tool_with_mock, mock_jenkins_server):
        """Получение логов билда — mock console output."""
        mock_jenkins_server.get_job_info.return_value = {
            "lastBuild": {"number": 3}
        }
        mock_jenkins_server.get_build_console_output.return_value = (
            "Started by user admin\n"
            "Building in workspace /var/jenkins_home/workspace/test\n"
            "Finished: SUCCESS"
        )

        result = jenkins_tool_with_mock.execute(
            action="logs",
            job_name="my-pipeline",
        )

        assert "Логи билда" in result
        assert "SUCCESS" in result


class TestPipelineList:
    """Тесты списка jobs."""

    def test_list_jobs(self, jenkins_tool_with_mock, mock_jenkins_server):
        """Список из 2 jobs — проверяем имена и статусы."""
        mock_jenkins_server.get_all_jobs.return_value = [
            {"name": "frontend-build", "color": "blue"},
            {"name": "backend-build", "color": "red"},
        ]

        result = jenkins_tool_with_mock.execute(action="list")

        assert "frontend-build" in result
        assert "backend-build" in result
        assert "SUCCESS" in result
        assert "FAILED" in result

    def test_list_empty(self, jenkins_tool_with_mock, mock_jenkins_server):
        """Пустой список jobs — должно быть сообщение 'Нет Jenkins jobs'."""
        mock_jenkins_server.get_all_jobs.return_value = []

        result = jenkins_tool_with_mock.execute(action="list")

        assert "Нет Jenkins jobs" in result


class TestPipelineJenkinsfile:
    """Тесты генерации Jenkinsfile."""

    def test_generate_jenkinsfile(self, jenkins_tool_with_mock, mock_jenkins_server):
        """
        Проверяем, что сгенерированный Jenkinsfile содержит стадии.
        При создании job генерируется Jenkinsfile с stages.
        """
        mock_jenkins_server.job_exists.return_value = False

        result = jenkins_tool_with_mock.execute(
            action="create",
            job_name="test-app",
            stages=["build", "test", "deploy"],
        )

        # В результате содержится Jenkinsfile с нужными стадиями.
        assert "Build" in result
        assert "Test" in result
        assert "Deploy" in result


class TestPipelineErrors:
    """Тесты обработки ошибок."""

    def test_connection_error(self, jenkins_tool_with_mock, mock_jenkins_server):
        """
        Ошибка подключения к Jenkins — side_effect=Exception.
        Проверяем, что ошибка обрабатывается корректно.
        """
        mock_jenkins_server.job_exists.side_effect = Exception("Connection refused")

        result = jenkins_tool_with_mock.execute(
            action="create",
            job_name="test-app",
        )

        assert "Ошибка" in result
        assert "Connection refused" in result
