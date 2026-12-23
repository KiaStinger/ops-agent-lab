"""
=======================================================
Тесты для ToolRegistry (agent/registry.py)
=======================================================

Тестируем реестр инструментов:
- Регистрация tools
- Поиск по имени
- Генерация формата Claude API
- Валидация схем
- Диспетчеризация выполнения
"""

import pytest
from unittest.mock import MagicMock, patch

from agent.registry import ToolRegistry


class TestToolRegistryBasic:
    """Базовые тесты регистрации и поиска tools."""

    def test_register_all_tools(self, populated_registry):
        """Проверяем, что все 4 инструмента зарегистрированы."""
        assert populated_registry.tool_count == 4

    def test_get_tool_by_name(self, populated_registry, jenkins_tool):
        """Проверяем получение tool по имени — должен вернуть тот же экземпляр."""
        found = populated_registry.get_tool("jenkins_pipeline")
        assert found is jenkins_tool

    def test_get_nonexistent_tool(self, populated_registry):
        """Проверяем, что поиск несуществующего tool возвращает None."""
        result = populated_registry.get_tool("nonexistent_tool")
        assert result is None

    def test_execute_nonexistent_raises(self, populated_registry):
        """Проверяем, что выполнение несуществующего tool вызывает ValueError."""
        with pytest.raises(ValueError, match="not found"):
            populated_registry.execute("nonexistent_tool", {"action": "test"})


class TestToolRegistryClaudeFormat:
    """Тесты формата Claude API для tools."""

    def test_get_tools_for_claude_format(self, populated_registry):
        """
        Проверяем, что каждый tool в формате Claude API содержит
        обязательные поля: name, description, input_schema с type и properties.
        """
        tools = populated_registry.get_tools_for_claude()
        assert len(tools) == 4

        for tool_dict in tools:
            # Обязательные поля верхнего уровня.
            assert "name" in tool_dict
            assert "description" in tool_dict
            assert "input_schema" in tool_dict

            schema = tool_dict["input_schema"]
            # input_schema должен быть JSON Schema объектом.
            assert schema.get("type") == "object"
            assert "properties" in schema

    def test_all_tools_have_valid_schemas(self, populated_registry):
        """
        Проверяем, что у каждого tool:
        - name не пустое
        - description не пустое
        - action присутствует в properties (все наши tools используют action)
        """
        tools = populated_registry.get_tools_for_claude()

        for tool_dict in tools:
            assert tool_dict["name"], "Имя tool не должно быть пустым"
            assert tool_dict["description"], "Описание tool не должно быть пустым"

            properties = tool_dict["input_schema"].get("properties", {})
            assert "action" in properties, (
                f"Tool '{tool_dict['name']}' не содержит 'action' в properties"
            )

    def test_tool_names_unique(self, populated_registry):
        """Проверяем, что имена tools уникальны (нет дубликатов)."""
        tools = populated_registry.get_tools_for_claude()
        names = [t["name"] for t in tools]
        assert len(names) == len(set(names)), "Обнаружены дублирующиеся имена tools"


class TestToolRegistryExecute:
    """Тесты выполнения tools через реестр."""

    def test_execute_dispatches(self):
        """
        Проверяем, что execute() находит tool и вызывает его execute().
        Используем мок вместо реального tool.
        """
        registry = ToolRegistry()

        # Создаём мок tool.
        mock_tool = MagicMock()
        mock_tool.name = "test_tool"
        mock_tool.execute.return_value = "результат выполнения"

        registry.register(mock_tool)

        # Вызываем execute через реестр.
        result = registry.execute("test_tool", {"action": "test", "param": "value"})

        # Проверяем, что execute() вызван с правильными параметрами.
        mock_tool.execute.assert_called_once_with(action="test", param="value")
        assert result == "результат выполнения"
