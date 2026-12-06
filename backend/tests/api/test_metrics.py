import uuid

import pytest

from desk.api.routes_history import histogram, latency_stats, percentile


def test_percentile_linear_interpolation():
    xs = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]
    assert percentile(xs, 50) == 55.0
    assert percentile(xs, 95) == pytest.approx(95.5)
    assert percentile([7], 95) == 7.0
    assert percentile([], 50) is None
    assert percentile([300, 100, 200], 50) == 200.0  # unsorted input


def test_histogram_buckets_by_lower_edge():
    h = {b["bucket_ms"]: b["count"] for b in histogram([0, 49, 50, 99, 150, 700, 9000])}
    assert h[0] == 2 and h[50] == 2 and h[100] == 1 and h[500] == 1 and h[5000] == 1
    assert sum(h.values()) == 7


def test_latency_stats_empty():
    s = latency_stats([])
    assert s["p50_ms"] is None and s["count"] == 0 and len(s["histogram"]) > 0


@pytest.mark.db
def test_latency_endpoint_uses_network_orders(db, authed, monkeypatch):
    from desk import settings
    from desk.db import execute

    net = f"t{uuid.uuid4().hex[:8]}"  # isolated network label so other tests' orders do not count
    monkeypatch.setattr(settings, "active_network", lambda: net)
    for i, lat in enumerate([100, 200, 300, 400, None]):
        execute("INSERT INTO orders (id, client_order_id, network, kind, symbol, side, size, order_type, state, "
                "latency_ms) VALUES (:id, :c, :n, 'entry', 'BTC', 'buy', 0.01, 'limit', 'filled', :l)",
                {"id": uuid.uuid4(), "c": f"0x{i:032x}", "n": net, "l": lat})
    body = authed.get("/api/metrics/latency").json()
    assert body["network"] == net
    assert body["count"] == 4
    assert body["p50_ms"] == 250.0
    assert body["p95_ms"] == pytest.approx(385.0)
    assert sum(b["count"] for b in body["histogram"]) == 4
