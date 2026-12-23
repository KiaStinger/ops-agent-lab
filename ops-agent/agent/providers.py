"""One provider selection path for the CLI, web app and delegated tasks."""


def create_client(config):
    provider = config.get("provider", "anthropic")
    if provider == "groq":
        from agent.llm_groq import GroqLLMClient as Client
    elif provider == "gemini":
        from agent.llm_gemini import GeminiLLMClient as Client
    elif provider == "anthropic":
        from agent.llm import LLMClient as Client
    else:
        raise ValueError(f"Unknown LLM provider: {provider}")
    return Client(config)
