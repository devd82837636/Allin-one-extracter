from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from app.config import Config
from app.adapters.base import BaseAdapter
from app.adapters.public_html import PublicHtmlAdapter
from app.adapters.recipe_api import RecipeAdapter
from app.adapters.universal import AutoAdapter

log = logging.getLogger(__name__)


def _load_dir(directory: Path, adapters: list[BaseAdapter]) -> None:
    if not directory or not Path(directory).is_dir():
        return
    for file in sorted(Path(directory).glob("*.json")):
        try:
            recipe = json.loads(file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as exc:
            log.warning("skipping bad recipe %s: %s", file.name, exc)
            continue
        if not isinstance(recipe, dict):
            continue
        if not recipe.get("id"):
            recipe["id"] = file.stem
        adapters.append(RecipeAdapter(recipe))
        log.info("loaded recipe: %s", recipe["id"])


def load_adapters(cfg: Config) -> list[BaseAdapter]:
    adapters: list[BaseAdapter] = []
    _load_dir(Path(cfg.recipes_dir), adapters)
    user_dir = getattr(cfg, "user_recipes_dir", None)
    if user_dir and Path(user_dir).resolve() != Path(cfg.recipes_dir).resolve():
        _load_dir(Path(user_dir), adapters)
    adapters.append(AutoAdapter())
    adapters.append(PublicHtmlAdapter())
    return adapters


def find_adapter(url: str, adapters: list[BaseAdapter]) -> Optional[BaseAdapter]:
    for adapter in adapters:
        if adapter.id not in {"public", "auto"} and adapter.matches(url):
            return adapter
    for adapter in adapters:
        if adapter.id == "auto":
            return adapter
    for adapter in adapters:
        if adapter.id == "public":
            return adapter
    return None


def get_adapter(url: str, adapters: list[BaseAdapter]) -> Optional[BaseAdapter]:
    """Prefer a recipe named in the url, else the universal reader."""
    return find_adapter(url, adapters)


def recipe_adapters(adapters: list[BaseAdapter]) -> list[RecipeAdapter]:
    return [a for a in adapters if isinstance(a, RecipeAdapter)]


def adapter_by_id(adapters: list[BaseAdapter], adapter_id: str) -> Optional[BaseAdapter]:
    for adapter in adapters:
        if adapter.id == adapter_id:
            return adapter
    return None


def save_recipe(cfg: Config, recipe: dict) -> Path:
    """Persist a generated recipe so it survives restarts and can be edited."""
    directory = Path(getattr(cfg, "user_recipes_dir", None) or (Path(cfg.data_dir) / "recipes"))
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{recipe['id']}.json"
    path.write_text(json.dumps(recipe, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def register_recipe(adapters: list[BaseAdapter], recipe: dict) -> RecipeAdapter:
    """Add or replace a recipe in the live adapter list."""
    adapter = RecipeAdapter(recipe)
    for idx, existing in enumerate(adapters):
        if isinstance(existing, RecipeAdapter) and existing.id == adapter.id:
            adapters[idx] = adapter
            return adapter
    insert_at = next(
        (idx for idx, item in enumerate(adapters) if item.id in {"auto", "public"}),
        len(adapters),
    )
    adapters.insert(insert_at, adapter)
    return adapter
