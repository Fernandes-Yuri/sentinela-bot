"""Testes unitários do watchdog preventivo (RAM, pool DB e latência)."""
from __future__ import annotations

from sentinel import watchdog


def test_watchdog_ram_thresholds():
    state = watchdog.WatchdogState()
    assert watchdog.evaluate_metrics({"pct": 65, "avail_mb": 700}, None, True, 12.0, state) == []

    warn_alerts = watchdog.evaluate_metrics({"pct": 82, "avail_mb": 360}, None, True, 12.0, state)
    assert len(warn_alerts) == 1
    assert warn_alerts[0]["key"] == "ram_warn"
    assert warn_alerts[0]["nivel"] == "WARN"

    crit_alerts = watchdog.evaluate_metrics({"pct": 92, "avail_mb": 160}, None, True, 12.0, state)
    assert len(crit_alerts) == 1
    assert crit_alerts[0]["key"] == "ram_crit"
    assert crit_alerts[0]["nivel"] == "CRIT"


def test_watchdog_db_pool_saturation_streak():
    state = watchdog.WatchdogState()
    stats = {"db_pool": {"size": 5, "num_idle": 0, "max_connections": 5}}

    # 1º ciclo não dispara ainda (evita falso positivo pontual)
    assert watchdog.evaluate_metrics({"pct": 40, "avail_mb": 1200}, stats, True, 10.0, state) == []
    # 2º ciclo consecutivo dispara
    alerts = watchdog.evaluate_metrics({"pct": 40, "avail_mb": 1200}, stats, True, 10.0, state)
    assert any(a["key"] == "db_pool_saturated" for a in alerts)

    # Recuperação zera o contador
    ok_stats = {"db_pool": {"size": 5, "num_idle": 2, "max_connections": 5}}
    assert watchdog.evaluate_metrics({"pct": 40, "avail_mb": 1200}, ok_stats, True, 10.0, state) == []
    assert state.db_saturated_streak == 0


def test_watchdog_edge_concurrency_and_ready():
    state = watchdog.WatchdogState()
    stats = {"active_http_connections": 210, "max_concurrent_requests": 256}

    alerts_1 = watchdog.evaluate_metrics({"pct": 40, "avail_mb": 1200}, stats, False, 100.0, state)
    assert [a["key"] for a in alerts_1] == ["edge_concurrency_high"]

    alerts_2 = watchdog.evaluate_metrics({"pct": 40, "avail_mb": 1200}, stats, False, 100.0, state)
    keys = {a["key"] for a in alerts_2}
    assert keys == {"edge_concurrency_high", "ready_degraded"}
