"""CB_* settings must reach the per-server CircuitBreakerRegistry."""

from __future__ import annotations

from localweave.config import Settings
from localweave.main import build_circuit_breaker_registry


def test_registry_uses_cb_settings(tmp_path) -> None:
    settings = Settings(
        data_dir=str(tmp_path),
        cb_failure_threshold=7,
        cb_recovery_timeout=45,
    )

    registry = build_circuit_breaker_registry(settings)
    breaker = registry.get("context7")

    assert breaker.config.failure_threshold == 7
    assert breaker.config.recovery_timeout == 45.0


def test_registry_defaults_match_previous_behaviour(tmp_path) -> None:
    registry = build_circuit_breaker_registry(Settings(data_dir=str(tmp_path)))

    assert registry.default_config.failure_threshold == 3
    assert registry.default_config.recovery_timeout == 30.0
