"""Load optional local TOML test configuration."""
from pathlib import Path

from x_claw.config.settings import Settings

def load_test_settings(environ: dict[str, str] | None = None) -> Settings:
    path = Path(__file__).with_name("test.toml")
    return Settings.load(path if path.exists() else Path(__file__).with_name("test.toml.example"), environ=environ)
