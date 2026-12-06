from pathlib import Path
from typing import List, Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT_WORKSPACES = str((Path(__file__).resolve().parents[3] / "workspaces").resolve())


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    PROJECT_NAME: str = "FORMA"
    TAGLINE: str = "Give thought its form."
    ENV: str = "development"

    # MongoDB Atlas / Local Connection
    MONGODB_URI: str = Field(
        default="mongodb://localhost:27017",
        description="MongoDB connection string (Atlas or local)",
    )
    MONGODB_DATABASE: str = Field(
        default="forma_db",
        description="MongoDB database name",
    )
    MONGODB_SERVER_SELECTION_TIMEOUT_MS: int = 15000
    MONGODB_CONNECT_TIMEOUT_MS: int = 10000

    # Networking & CORS
    FRONTEND_ORIGIN: str = Field(
        default="http://localhost:5173",
        description="Allowed frontend origin for CORS and cookies",
    )
    ALLOWED_ORIGINS: List[str] = [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
    ]
    BACKEND_URL: str = "http://localhost:8000"

    # Sessions & Security
    SESSION_SECRET: str = Field(
        default="forma_super_secure_session_secret_key_min_32_chars_long_12345",
        description="Cryptographic secret used for HMAC signatures and session hashing",
    )
    SESSION_COOKIE_NAME: str = "forma_session"
    CSRF_COOKIE_NAME: str = "forma_csrf"
    SESSION_MAX_AGE_SECONDS: int = 60 * 60 * 24 * 7  # 7 days
    SESSION_REMEMBER_ME_DAYS: int = 30  # 30 days
    COOKIE_SECURE: bool = False  # Overridden to True if ENV == 'production'
    COOKIE_SAMESITE: str = "lax"
    COOKIE_HTTPONLY: bool = True

    # Password Reset & Email Verification
    PASSWORD_RESET_TOKEN_EXPIRE_MINUTES: int = 60
    EMAIL_VERIFICATION_TOKEN_EXPIRE_MINUTES: int = 1440  # 24 hours
    EMAIL_VERIFICATION_OTP_EXPIRE_MINUTES: int = 15
    REQUIRE_EMAIL_VERIFICATION: bool = True

    # Email Delivery Configuration
    EMAIL_PROVIDER: str = "console"  # 'console', 'smtp', or 'mock'
    SMTP_HOST: Optional[str] = None
    SMTP_PORT: int = 587
    SMTP_USERNAME: Optional[str] = None
    SMTP_PASSWORD: Optional[str] = None
    SMTP_FROM_EMAIL: str = "noreply@forma.ai"
    SMTP_TLS: bool = True

    # AI Provider Integration (Local Ollama / Groq / Hugging Face / Google Gemini / OpenAI)
    AI_PROVIDER: str = "auto"  # 'auto', 'local_llm', 'ollama', 'groq', 'huggingface', 'gemini', or 'openai'
    GROQ_API_KEY: Optional[str] = None
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    HUGGINGFACE_API_KEY: Optional[str] = None
    HF_TOKEN: Optional[str] = None
    HUGGINGFACE_MODEL: str = "Qwen/Qwen2.5-Coder-32B-Instruct"
    GEMINI_API_KEY: Optional[str] = None
    GEMINI_MODEL: str = "gemini-3.8-flash"
    OPENAI_API_KEY: Optional[str] = None
    OPENAI_MODEL: str = "gpt-4o-mini"
    LLM_BASE_URL: Optional[str] = None
    LLM_LOCAL_MODEL: str = "qwen2.5-coder:7b"
    AI_MAX_RETRIES: int = 2
    AI_TIMEOUT_SECONDS: int = 120
    LOCAL_LLM_TIMEOUT_SECONDS: int = 300
    LOCAL_LLM_MAX_CONTEXT_CHARS: int = 24000
    AI_TEMPERATURE: float = 0.25
    AI_NUM_CTX: Optional[int] = None  # None preserves Ollama Modelfile num_ctx; set integer to override
    AI_MAX_OUTPUT_TOKENS: Optional[int] = None  # None preserves Modelfile num_predict/default
    AI_GENERATION_CONCURRENCY: int = 2
    AI_LOCAL_CONCURRENCY: int = 1
    AI_PLAN_ARCHITECTURE_WITH_LOCAL_LLM: bool = False
    AI_ENABLE_BACKEND_LLM: bool = True
    AI_ENABLE_INTEGRATION_AGENT: bool = True
    AI_LOCAL_CODEGEN_BUDGET_SECONDS: int = 85  # Caps local LLM codegen so build+verify always finishes under ~3-4 min

    # Autonomous Workspace & Sandbox Execution
    WORKSPACES_DIR: str = _REPO_ROOT_WORKSPACES
    SANDBOX_MODE: str = "auto"  # 'auto', 'docker', or 'local_restricted'
    SANDBOX_INSTALL_TIMEOUT_SECONDS: int = 180
    SANDBOX_BUILD_TIMEOUT_SECONDS: int = 120
    MAX_REPAIR_ITERATIONS: int = 3
    RUN_LIVE_BUILD_VALIDATION: bool = True  # Automatically runs build/syntax/runtime validation before completion

    # Google OAuth
    GOOGLE_CLIENT_ID: Optional[str] = None
    GOOGLE_CLIENT_SECRET: Optional[str] = None

    # Rate Limiting
    RATE_LIMIT_ENABLED: bool = True
    RATE_LIMIT_LOGIN_MAX: int = 5
    RATE_LIMIT_LOGIN_WINDOW_SECONDS: int = 60
    RATE_LIMIT_REGISTER_MAX: int = 5
    RATE_LIMIT_REGISTER_WINDOW_SECONDS: int = 60
    RATE_LIMIT_FORGOT_MAX: int = 3
    RATE_LIMIT_FORGOT_WINDOW_SECONDS: int = 300

    @property
    def is_production(self) -> bool:
        return self.ENV.lower() == "production"

    @property
    def cookie_secure_effective(self) -> bool:
        return True if self.is_production else self.COOKIE_SECURE

settings = Settings()