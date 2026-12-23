"""
BaseTool — abstract base class for all agent tools.

Every tool must declare:
- ``name``              — unique string identifier used by the LLM.
- ``description``       — plain-English description; tells the LLM *when* to use it.
- ``parameters_model``  — Pydantic BaseModel that defines the tool's input schema.
- ``execute(**kwargs)`` — implementation; always returns a plain string.

The :meth:`to_claude_tool` method converts these into the dict format expected
by the Claude / Groq API automatically.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from pydantic import BaseModel


class BaseTool(ABC):
    """
    Абстрактный базовый класс для всех инструментов агента.

    Каждый tool ОБЯЗАН определить:
        - name: уникальное имя (строка)
        - description: описание для Claude (строка)
        - parameters_model: Pydantic-модель параметров (класс)
        - execute(): метод выполнения (функция)

    ABC — Abstract Base Class. Декоратор @abstractmethod
    гарантирует, что дочерний класс переопределит метод.
    Если не переопределит — Python выбросит TypeError
    при попытке создать экземпляр.
    """

    # Имя инструмента — используется как идентификатор.
    # Claude будет вызывать tool по этому имени.
    # Пример: "jenkins_create_pipeline"
    name: str = ""

    # Описание для Claude — объясняет, ЧТО делает tool и КОГДА его вызывать.
    # Чем точнее описание, тем лучше Claude понимает, когда использовать tool.
    # Пример: "Создаёт Jenkins pipeline (Jenkinsfile) для CI/CD.
    #          Используй, когда нужно настроить автоматическую сборку,
    #          тестирование или деплой проекта."
    description: str = ""

    # Pydantic-модель параметров.
    # Определяется в каждом конкретном tool как вложенный класс.
    # Пример:
    #   class Parameters(BaseModel):
    #       name: str = Field(description="Имя pipeline")
    parameters_model: type[BaseModel] = None

    @abstractmethod
    def execute(self, **kwargs) -> str:
        """
        Выполнить инструмент.

        Это ГЛАВНЫЙ метод — здесь происходит реальная работа:
        - Jenkins: создание pipeline через API
        - Ansible: запуск playbook
        - OpenShift: создание ресурсов в кластере
        - Metrics: запрос метрик из Prometheus

        Args:
            **kwargs: параметры от Claude (соответствуют parameters_model).
                     Пример: name="nginx", image="nginx:latest", replicas=3

        Returns:
            строка с результатом выполнения.
            Этот результат будет отправлен обратно Claude.
            Пример: "Deployment 'nginx' создан: 3/3 реплик running"
        """
        pass

    def get_parameters_schema(self) -> dict:
        """
        Получить JSON Schema параметров.

        Вызывает Pydantic .model_json_schema() для автоматической
        генерации JSON Schema из Python-класса.

        Returns:
            dict — JSON Schema.

        Если parameters_model не задан, возвращает пустую схему
        (tool без параметров).
        """
        if self.parameters_model is None:
            return {"type": "object", "properties": {}}

        # model_json_schema() — метод Pydantic.
        # Генерирует полную JSON Schema из модели.
        schema = self.parameters_model.model_json_schema()

        # "title" — внутреннее поле Pydantic, не нужно API.
        # "$defs" оставляем — они нужны для резолвинга $ref ссылок.
        # Anthropic поддерживает $defs в JSON Schema.
        # Groq — нет, поэтому llm_groq.py инлайнит их перед отправкой.
        schema.pop("title", None)

        return schema

    def to_claude_tool(self) -> dict:
        """
        Преобразовать tool в формат Claude API.

        Возвращает словарь, который передаётся в параметр `tools`
        при вызове Claude messages.create().

        Формат Claude API для tool:
        {
            "name": "jenkins_create_pipeline",
            "description": "Создаёт Jenkins pipeline...",
            "input_schema": {
                "type": "object",
                "properties": {
                    "job_name": {"type": "string", ...},
                    "stages": {"type": "array", ...}
                },
                "required": ["job_name"]
            }
        }

        Returns:
            dict в формате Claude Tools API
        """
        return {
            "name": self.name,
            "description": self.description,
            "input_schema": self.get_parameters_schema()
        }
