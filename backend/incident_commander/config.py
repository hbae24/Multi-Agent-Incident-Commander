"""Environment-driven configuration (12-factor style)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def load_dotenv(path: str | Path = ".env") -> None:
    """Minimal .env loader (KEY=VALUE lines, # comments). Real environment variables always win."""
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        v = v.split(" #", 1)[0].strip().strip('"').strip("'")
        if v:
            os.environ.setdefault(k.strip(), v)


def _env_list(name: str, default: str) -> list[str]:
    return [x.strip() for x in os.getenv(name, default).split(",") if x.strip()]


@dataclass
class AppConfig:
    data_dir: Path = field(default_factory=lambda: Path(os.getenv("IC_DATA_DIR", "./data")))
    demo_delay_ms: int = field(default_factory=lambda: int(os.getenv("IC_DEMO_DELAY_MS", "300")))
    max_critic_rounds: int = field(default_factory=lambda: int(os.getenv("IC_MAX_CRITIC_ROUNDS", "2")))
    cors_origins: list[str] = field(default_factory=lambda: _env_list("IC_CORS_ORIGINS", "http://localhost:3000,http://127.0.0.1:3000"))
    llm_model: str | None = field(default_factory=lambda: os.getenv("IC_LLM_MODEL") or None)
    reasoner_override: str = field(default_factory=lambda: os.getenv("IC_REASONER", "").lower())

    @property
    def db_path(self) -> Path:
        return self.data_dir / "incident_commander.db"

    @property
    def checkpoint_path(self) -> Path:
        return self.data_dir / "checkpoints.db"

    @property
    def reasoner(self) -> str:
        return "llm" if self.llm_model and self.reasoner_override != "heuristic" else "heuristic"

    @property
    def langsmith_enabled(self) -> bool:
        return os.getenv("LANGSMITH_TRACING", "").lower() == "true" and bool(os.getenv("LANGSMITH_API_KEY"))
