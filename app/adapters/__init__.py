from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

from app.config import Config
from app.adapters.base import BaseAdapter
from app.adapters.public_html import PublicHtmlAdapter
from app.adapters.recipe_api import RecipeAdapter

log = logging.getLogger(__name__)


def load_adapters(cfg: Config) -> list[BaseAdapter]:
    adapters: list[BaseAdapter] = []
    recipes_dir = Path(cfg.recipes_dir)
    if recipes_dir.is_dir():
        for file in sorted(recipes_dir.glob("*.json")):
            try:
                recipe = json.loads(file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as exc:
                log.warning("skipping bad recipe %s: %s", file.name, exc)
                continue
            if not recipe.get("id"):
                recipe["id"] = file.stem
            adapters.append(RecipeAdapter(recipe))
            log.info("loaded recipe: %s", recipe["id"])
    adapters.append(PublicHtmlAdapter())
    return adapters


def find_adapter(url: str, adapters: list[BaseAdapter]) -> Optional[BaseAdapter]:
    for adapter in adapters:
        if adapter.id != "public" and adapter.matches(url):
            return adapter
    for adapter in adapters:
        if adapter.id == "public":
            return adapter
    return None


def get_adapter(url: str, adapters: list[BaseAdapter]) -> Optional[BaseAdapter]:
    """Prefer a recipe named in the url, else the public scraper."""
    return find_adapter(url, adapters)


def recipe_adapters(adapters: list[BaseAdapter]) -> list[RecipeAdapter]:
    return [a for a in adapters if isinstance(a, RecipeAdapter)]


def adapter_by_id(adapters: list[BaseAdapter], adapter_id: str) -> Optional[BaseAdapter]:
    for adapter in adapters:
        if adapter.id == adapter_id:
            return adapter
    return None
