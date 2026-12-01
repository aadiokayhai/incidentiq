from functools import lru_cache
from langchain_core.language_models.chat_models import BaseChatModel

from app.config import get_settings


def get_llm(temperature: float = 0.0) -> BaseChatModel:
    """Return configured LangChain chat model with native tool-calling & structured output."""
    settings = get_settings()
    provider = settings.LLM_PROVIDER.lower().strip()

    if provider == "gemini":
        from langchain_google_genai import ChatGoogleGenerativeAI

        return ChatGoogleGenerativeAI(
            model=settings.GEMINI_MODEL,
            google_api_key=settings.GEMINI_API_KEY,
            temperature=temperature,
            convert_system_message_to_human=False,
        )

    if provider == "openai":
        from langchain_openai import ChatOpenAI

        return ChatOpenAI(
            model=settings.OPENAI_MODEL,
            api_key=settings.OPENAI_API_KEY,
            temperature=temperature,
        )

    if provider == "ollama":
        from langchain_ollama import ChatOllama

        return ChatOllama(
            model=settings.OLLAMA_MODEL,
            base_url=settings.OLLAMA_BASE_URL,
            temperature=temperature,
        )

    raise ValueError(f"Unsupported LLM_PROVIDER: {settings.LLM_PROVIDER}")


@lru_cache(maxsize=1)
def get_active_model_name() -> str:
    settings = get_settings()
    provider = settings.LLM_PROVIDER.lower().strip()
    if provider == "gemini":
        return settings.GEMINI_MODEL
    if provider == "openai":
        return settings.OPENAI_MODEL
    if provider == "ollama":
        return settings.OLLAMA_MODEL
    return "unknown"
