"""Application configuration via pydantic-settings."""

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Service configuration.

    Values are loaded from environment variables with the EDUCONTENT_ prefix,
    falling back to the defaults below for local development.
    """

    app_name: str = "educontent-ai"
    environment: str = "development"
    log_level: str = "INFO"

    # --- Downstream services ---
    classifier_service_url: str = "http://localhost:8001"
    llm_service_url: str = "http://localhost:8002"

    # --- Auth ---
    jwt_secret: str = "dev-secret"
    jwt_algorithm: str = "HS256"

    # --- LLM provider ---
    llm_api_key: str = "test-key"

    # --- Rate limiting ---
    max_concurrent_llm_calls: int = 20

    model_config = {"env_prefix": "EDUCONTENT_"}


settings = Settings()
