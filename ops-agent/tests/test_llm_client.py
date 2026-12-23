"""
=======================================================
Тесты для LLMClient (agent/llm.py)
=======================================================

Тестируем обёртку над Anthropic Claude API:
- Инициализация с валидным/невалидным ключом
- Отправка сообщений и ведение истории
- Отправка результатов tool
- Сброс истории
- Получение информации о токенах

anthropic.Anthropic мокается через @patch.
"""

import pytest
from unittest.mock import patch, MagicMock

from agent.llm import LLMClient


class TestLLMClientInit:
    """Тесты инициализации клиента."""

    def test_init_valid_key(self, sample_config):
        """
        Инициализация с валидным API-ключом — объект создаётся успешно.
        Мокаем anthropic.Anthropic, чтобы не делать реальный HTTP-запрос.
        """
        with patch("anthropic.Anthropic") as mock_anthropic:
            client = LLMClient(sample_config["llm"])

            assert client.model == "claude-sonnet-4-20250514"
            assert client.max_tokens == 1024
            assert client.system_prompt == "You are a test DevOps agent."
            assert client.conversation_history == []
            mock_anthropic.assert_called_once()

    def test_init_missing_key(self, sample_config, monkeypatch):
        """
        Инициализация без API-ключа — должен быть ValueError.
        Удаляем переменную окружения перед тестом.
        """
        monkeypatch.delenv("TEST_ANTHROPIC_API_KEY", raising=False)

        with pytest.raises(ValueError, match="API key not found"):
            LLMClient(sample_config["llm"])


class TestLLMClientChat:
    """Тесты отправки сообщений."""

    def test_chat_adds_history(self, sample_config):
        """
        Вызов chat() добавляет 2 записи в историю:
        1. user message
        2. assistant response (от Claude)
        """
        with patch("anthropic.Anthropic") as mock_anthropic:
            # Настраиваем мок ответа Claude.
            mock_response = MagicMock()
            mock_response.content = [MagicMock(type="text", text="Привет!")]
            mock_response.stop_reason = "end_turn"
            mock_response.usage.input_tokens = 10
            mock_response.usage.output_tokens = 5

            mock_client = MagicMock()
            mock_client.messages.create.return_value = mock_response
            mock_anthropic.return_value = mock_client

            client = LLMClient(sample_config["llm"])

            # Вызываем chat.
            tools = [{"name": "test", "description": "test", "input_schema": {}}]
            response = client.chat("Привет", tools)

            # Должно быть 2 записи: user + assistant.
            assert len(client.conversation_history) == 2
            assert client.conversation_history[0]["role"] == "user"
            assert client.conversation_history[0]["content"] == "Привет"
            assert client.conversation_history[1]["role"] == "assistant"


class TestLLMClientToolResult:
    """Тесты отправки результатов tool."""

    def test_send_tool_result_format(self, sample_config):
        """
        Проверяем, что send_tool_result добавляет tool_result блок
        в правильном формате в историю.
        """
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_response = MagicMock()
            mock_response.content = [MagicMock(type="text", text="OK")]
            mock_response.stop_reason = "end_turn"
            mock_response.usage.input_tokens = 10
            mock_response.usage.output_tokens = 5

            mock_client = MagicMock()
            mock_client.messages.create.return_value = mock_response
            mock_anthropic.return_value = mock_client

            client = LLMClient(sample_config["llm"])

            tools = [{"name": "test", "description": "test", "input_schema": {}}]
            client.send_tool_result(
                tool_use_id="call_abc123",
                result="Deployment создан",
                tools=tools,
            )

            # Проверяем формат tool_result в истории.
            # send_tool_result добавляет 2 записи: user (tool_result) + assistant.
            assert len(client.conversation_history) == 2

            # Первая запись — tool_result.
            tool_result_msg = client.conversation_history[0]
            assert tool_result_msg["role"] == "user"
            assert isinstance(tool_result_msg["content"], list)
            assert tool_result_msg["content"][0]["type"] == "tool_result"
            assert tool_result_msg["content"][0]["tool_use_id"] == "call_abc123"
            assert tool_result_msg["content"][0]["content"] == "Deployment создан"


class TestLLMClientHistory:
    """Тесты управления историей."""

    def test_reset_history(self, sample_config):
        """
        reset_history() очищает историю — после сброса список пуст.
        """
        with patch("anthropic.Anthropic") as mock_anthropic:
            mock_response = MagicMock()
            mock_response.content = [MagicMock(type="text", text="OK")]
            mock_response.stop_reason = "end_turn"
            mock_response.usage.input_tokens = 10
            mock_response.usage.output_tokens = 5

            mock_client = MagicMock()
            mock_client.messages.create.return_value = mock_response
            mock_anthropic.return_value = mock_client

            client = LLMClient(sample_config["llm"])

            # Добавляем записи в историю.
            tools = [{"name": "test", "description": "test", "input_schema": {}}]
            client.chat("Тест 1", tools)
            client.chat("Тест 2", tools)
            assert len(client.conversation_history) > 0

            # Сбрасываем историю.
            client.reset_history()
            assert len(client.conversation_history) == 0


class TestLLMClientTokenUsage:
    """Тесты получения информации о токенах."""

    def test_get_token_usage(self, sample_config):
        """
        get_token_usage() возвращает input_tokens и output_tokens из ответа.
        """
        with patch("anthropic.Anthropic"):
            client = LLMClient(sample_config["llm"])

            # Создаём мок ответа с информацией о токенах.
            mock_response = MagicMock()
            mock_response.usage.input_tokens = 150
            mock_response.usage.output_tokens = 75

            usage = client.get_token_usage(mock_response)

            assert usage["input_tokens"] == 150
            assert usage["output_tokens"] == 75
