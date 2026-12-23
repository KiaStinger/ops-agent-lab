"""
Jenkins Pipeline Tool — CI/CD pipeline management via the Jenkins REST API.

Creates pipeline jobs with generated Jenkinsfiles, triggers builds, streams logs,
and lists job statuses. Supports build/test/push/deploy stage generation.
"""

from __future__ import annotations

import os
from typing import Optional
from enum import Enum

from pydantic import BaseModel, Field
from rich.console import Console

from tools.base import BaseTool

console = Console()


# -------------------------------------------------------
# Pydantic-модели параметров для каждого действия
# -------------------------------------------------------
# Каждое действие (create, build, status) имеет свои параметры.
# Мы объединяем их в одну модель с полем "action".

class PipelineAction(str, Enum):
    """
    Доступные действия с Jenkins.

    Enum — перечисление. Ограничивает значения строго
    заданным списком. Claude не сможет передать невалидное
    действие — Pydantic отвергнет.
    """
    CREATE = "create"    # создать pipeline job
    BUILD = "build"      # запустить билд
    STATUS = "status"    # проверить статус билда
    LOGS = "logs"        # получить логи билда
    LIST = "list"        # список всех jobs


class PipelineParameters(BaseModel):
    """
    Параметры для Jenkins Pipeline Tool.

    Field() — функция Pydantic для описания поля:
    - description: описание для Claude (он это видит!)
    - default: значение по умолчанию
    """
    action: PipelineAction
    job_name: Optional[str] = Field(default=None, description="Jenkins job name (required for create/build/status/logs)")
    git_repo: Optional[str] = Field(default=None, description="Git repository URL for create")
    git_branch: Optional[str] = Field(default="main", description="Branch to build (default: main)")
    docker_image: Optional[str] = Field(default=None, description="Docker image name")
    stages: Optional[list[str]] = Field(default=None, description="Pipeline stages, e.g. ['build', 'test', 'deploy']")
    openshift_project: Optional[str] = Field(default=None, description="OpenShift project for deploy stage")
    build_number: Optional[int] = Field(default=None, description="Build number for status/logs (defaults to latest)")


class JenkinsPipelineTool(BaseTool):
    """
    Инструмент для управления Jenkins CI/CD pipelines.

    Наследует BaseTool и реализует:
    - name, description: метаинформация для Claude
    - parameters_model: PipelineParameters (схема параметров)
    - execute(): логика выполнения
    """

    name = "jenkins_pipeline"
    description = "Manage Jenkins CI/CD pipelines: create jobs, trigger builds, check status, read logs."
    parameters_model = PipelineParameters

    def __init__(self, config: dict):
        """
        Args:
            config: секция "jenkins" из config.yaml.
                    {url, username, token_env}
        """
        self.jenkins_url = config.get("url", "http://localhost:8080")
        self.username = config.get("username", "admin")

        # Токен из переменной окружения.
        token_env = config.get("token_env", "JENKINS_TOKEN")
        self.token = os.environ.get(token_env, "")

        # Jenkins-клиент создаётся лениво (при первом использовании).
        # Это позволяет агенту запуститься даже если Jenkins недоступен.
        self._server = None

    def _get_server(self):
        """
        Получить (или создать) подключение к Jenkins.

        Ленивая инициализация (Lazy Initialization) — паттерн,
        при котором объект создаётся только при первом обращении.
        Экономит ресурсы, если Jenkins не нужен в этой сессии.
        """
        if self._server is None:
            import jenkins
            self._server = jenkins.Jenkins(
                self.jenkins_url,
                username=self.username,
                password=self.token
            )
        return self._server

    def execute(self, **kwargs) -> str:
        """
        Выполнить действие с Jenkins.

        Диспетчеризация по полю action:
        - create → _create_pipeline()
        - build  → _build_job()
        - status → _get_status()
        - logs   → _get_logs()
        - list   → _list_jobs()
        """
        # Валидируем параметры через Pydantic.
        # Если Claude передал невалидные данные — будет ошибка,
        # которая вернётся Claude для исправления.
        params = PipelineParameters(**kwargs)

        action_handlers = {
            PipelineAction.CREATE: self._create_pipeline,
            PipelineAction.BUILD: self._build_job,
            PipelineAction.STATUS: self._get_status,
            PipelineAction.LOGS: self._get_logs,
            PipelineAction.LIST: self._list_jobs,
        }

        handler = action_handlers.get(params.action)
        return handler(params)

    def _create_pipeline(self, params: PipelineParameters) -> str:
        """
        Создать Jenkins pipeline job.

        Генерирует Jenkinsfile и создаёт job через API.
        """
        if not params.job_name:
            return "Ошибка: job_name обязателен для создания pipeline"

        # Генерируем Jenkinsfile.
        jenkinsfile = self._generate_jenkinsfile(params)

        # Jenkins job конфигурация — XML.
        # Это внутренний формат Jenkins для описания jobs.
        # Pipeline job использует тип "flow-definition".
        job_config_xml = f"""<?xml version='1.1' encoding='UTF-8'?>
<flow-definition plugin="workflow-job">
  <description>Pipeline для {params.job_name}, создан AI DevOps Agent</description>
  <definition class="org.jenkinsci.plugins.workflow.cps.CpsFlowDefinition" plugin="workflow-cps">
    <script>{jenkinsfile}</script>
    <sandbox>true</sandbox>
  </definition>
  <triggers/>
  <disabled>false</disabled>
</flow-definition>"""

        try:
            server = self._get_server()

            # Проверяем, существует ли job.
            if server.job_exists(params.job_name):
                # Если существует — обновляем конфигурацию.
                server.reconfig_job(params.job_name, job_config_xml)
                return (
                    f"Pipeline '{params.job_name}' обновлён.\n"
                    f"Jenkinsfile:\n```groovy\n{jenkinsfile}\n```"
                )
            else:
                # Если не существует — создаём.
                server.create_job(params.job_name, job_config_xml)
                return (
                    f"Pipeline '{params.job_name}' создан.\n"
                    f"Jenkinsfile:\n```groovy\n{jenkinsfile}\n```"
                )

        except Exception as e:
            return f"Ошибка создания pipeline: {str(e)}"

    def _generate_jenkinsfile(self, params: PipelineParameters) -> str:
        """
        Генерация Jenkinsfile из параметров.

        В продакшене здесь использовались бы Jinja2-шаблоны.
        Для простоты — генерируем строкой.
        """
        stages_list = params.stages or ["build", "test", "push", "deploy"]
        image = params.docker_image or f"registry.example.com/{params.job_name}"
        project = params.openshift_project or "myproject"
        branch = params.git_branch or "main"

        # Генерируем stage-блоки.
        stage_blocks = []

        for stage_name in stages_list:
            if stage_name == "build":
                stage_blocks.append(f"""
        stage('Build') {{
            steps {{
                sh 'docker build -t {image}:${{BUILD_NUMBER}} .'
            }}
        }}""")

            elif stage_name == "test":
                stage_blocks.append("""
        stage('Test') {
            steps {
                sh 'echo "Running tests..."'
                sh 'pytest tests/ || true'
            }
        }""")

            elif stage_name == "push":
                stage_blocks.append(f"""
        stage('Push Image') {{
            steps {{
                sh 'docker push {image}:${{BUILD_NUMBER}}'
            }}
        }}""")

            elif stage_name == "deploy":
                stage_blocks.append(f"""
        stage('Deploy to OpenShift') {{
            steps {{
                sh 'oc project {project}'
                sh 'oc set image deployment/{params.job_name} {params.job_name}={image}:${{BUILD_NUMBER}}'
                sh 'oc rollout status deployment/{params.job_name} --timeout=300s'
            }}
        }}""")

        stages_code = "\n".join(stage_blocks)

        return f"""pipeline {{
    agent any

    environment {{
        REGISTRY = '{image.rsplit("/", 1)[0] if "/" in image else "registry.example.com"}'
        IMAGE = '{image}'
    }}

    stages {{{stages_code}
    }}

    post {{
        success {{
            echo 'Pipeline завершён успешно!'
        }}
        failure {{
            echo 'Pipeline завершился с ошибкой!'
        }}
    }}
}}"""

    def _build_job(self, params: PipelineParameters) -> str:
        """Запустить билд Jenkins job."""
        if not params.job_name:
            return "Ошибка: job_name обязателен"

        try:
            server = self._get_server()
            queue_id = server.build_job(params.job_name)
            return (
                f"Билд запущен для '{params.job_name}'.\n"
                f"Queue ID: {queue_id}\n"
                f"Используй action=status для проверки."
            )
        except Exception as e:
            return f"Ошибка запуска билда: {str(e)}"

    def _get_status(self, params: PipelineParameters) -> str:
        """Получить статус билда."""
        if not params.job_name:
            return "Ошибка: job_name обязателен"

        try:
            server = self._get_server()

            if params.build_number:
                info = server.get_build_info(params.job_name, params.build_number)
            else:
                # Последний билд.
                job_info = server.get_job_info(params.job_name)
                last = job_info.get("lastBuild")
                if not last:
                    return f"Job '{params.job_name}' ещё не собирался"
                info = server.get_build_info(params.job_name, last["number"])

            return (
                f"Job: {params.job_name}\n"
                f"Build #: {info['number']}\n"
                f"Status: {info.get('result', 'IN PROGRESS')}\n"
                f"Duration: {info.get('duration', 0) // 1000}s\n"
                f"URL: {info.get('url', 'N/A')}"
            )
        except Exception as e:
            return f"Ошибка получения статуса: {str(e)}"

    def _get_logs(self, params: PipelineParameters) -> str:
        """Получить логи билда."""
        if not params.job_name:
            return "Ошибка: job_name обязателен"

        try:
            server = self._get_server()
            build_num = params.build_number

            if not build_num:
                job_info = server.get_job_info(params.job_name)
                last = job_info.get("lastBuild")
                if not last:
                    return "Нет билдов"
                build_num = last["number"]

            output = server.get_build_console_output(params.job_name, build_num)

            # Ограничиваем длину вывода (логи могут быть огромными).
            max_len = 3000
            if len(output) > max_len:
                output = f"... (обрезано, показаны последние {max_len} символов)\n" + output[-max_len:]

            return f"Логи билда #{build_num}:\n{output}"
        except Exception as e:
            return f"Ошибка получения логов: {str(e)}"

    def _list_jobs(self, params: PipelineParameters) -> str:
        """Список всех Jenkins jobs."""
        try:
            server = self._get_server()
            jobs = server.get_all_jobs()

            if not jobs:
                return "Нет Jenkins jobs"

            lines = ["Jenkins Jobs:"]
            for job in jobs:
                color = job.get("color", "notbuilt")
                # color в Jenkins: blue=success, red=fail, notbuilt, disabled
                status_map = {
                    "blue": "SUCCESS",
                    "red": "FAILED",
                    "yellow": "UNSTABLE",
                    "notbuilt": "NOT BUILT",
                    "disabled": "DISABLED",
                }
                status = status_map.get(color, color)
                lines.append(f"  - {job['name']} [{status}]")

            return "\n".join(lines)
        except Exception as e:
            return f"Ошибка получения списка jobs: {str(e)}"
