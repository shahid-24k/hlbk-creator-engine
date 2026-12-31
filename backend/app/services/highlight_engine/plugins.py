"""Optional modular game-specific enhancement plugins (universal engine never depends on these)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class GameEnhancerPlugin(ABC):
    """Optional enhancer for specific game genres; universal detection works without it."""

    name: str = "base"

    @abstractmethod
    def supports_game(self, game_title: str) -> bool:
        """Return True if this optional enhancer applies to the given game."""

    @abstractmethod
    def adjust_weights(self, base_weights: dict[str, float]) -> dict[str, float]:
        """Optionally tune visual/audio/ocr weights."""

    def extra_keywords(self) -> set[str]:
        return set()


class UniversalDefaultPlugin(GameEnhancerPlugin):
    name = "universal"

    def supports_game(self, game_title: str) -> bool:
        return True

    def adjust_weights(self, base_weights: dict[str, float]) -> dict[str, float]:
        return base_weights


class PluginRegistry:
    def __init__(self) -> None:
        self._plugins: list[GameEnhancerPlugin] = [UniversalDefaultPlugin()]

    def register(self, plugin: GameEnhancerPlugin) -> None:
        self._plugins.insert(0, plugin)

    def resolve(self, game_title: str) -> GameEnhancerPlugin:
        for plugin in self._plugins:
            if plugin.supports_game(game_title):
                return plugin
        return UniversalDefaultPlugin()


plugin_registry = PluginRegistry()
