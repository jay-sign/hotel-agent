"""Local settings for the hotel agent."""
from dataclasses import dataclass, field
import os
from pathlib import Path


ENV_PATH = Path(__file__).with_name(".env")


@dataclass(frozen=True)
class Settings:
    hotel_api_key: str = field(repr=False)
    gemini_model: str


def load_settings(path: Path = ENV_PATH) -> Settings:
    values = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        lines = []

    keys = {"HOTEL_API_KEY", "HOTEL_GEMINI_MODEL"}
    for line in lines:
        name, separator, value = line.strip().partition("=")
        name = name.strip()
        if not separator or name not in keys:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] in {'"', "'"} and value[-1] == value[0]:
            value = value[1:-1]
        values[name] = value

    hotel_key = os.environ.get("HOTEL_API_KEY", "").strip() or values.get("HOTEL_API_KEY", "").strip()
    gemini_model = os.environ.get("HOTEL_GEMINI_MODEL", "").strip() or values.get("HOTEL_GEMINI_MODEL", "").strip() or "auto"
    return Settings(hotel_api_key=hotel_key, gemini_model=gemini_model)
