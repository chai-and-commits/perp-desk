"""C4 order state machine: every legal path persists + emits events; illegal transitions are refused."""
from uuid import uuid4

import pytest

from desk.types import ALLOWED_TRANSITIONS, IllegalTransition, OrderState

LEGAL_PATHS = [
    ["checked", "submitted", "acknowledged", "filled"],
    ["checked", "submitted", "acknowledged", "partially_filled", "partially_filled", "filled"],
    ["checked", "submitted", "acknowledged", "partially_filled", "cancelled"],
    ["checked", "submitted", "acknowledged", "partially_filled", "expired"],
    ["checked", "submitted", "acknowledged", "cancelled"],
    ["checked", "submitted", "acknowledged", "expired"],
    ["checked", "submitted", "filled"],
    ["checked", "submitted", "partially_filled", "filled"],
    ["checked", "submitted", "rejected"],
    ["checked", "submitted", "cancelled"],
    ["checked", "submitted", "expired"],
    ["checked", "rejected"],
    ["checked", "cancelled"],
    ["rejected"],
]


def _new_order(network="paper"):
    from desk.execution.orders import create_order

    return create_order(network=network, client_order_id="0x" + uuid4().hex, kind="entry", symbol="BTC",
                        side="buy", size=0.001, order_type="limit", limit_px=50000.0, tif="Gtc")


def test_legal_paths_cover_every_allowed_edge():
    edges = {(s.value, d.value) for s, ds in ALLOWED_TRANSITIONS.items() for d in ds}
    covered = set()
    for path in LEGAL_PATHS:
        prev = "intent"
        for st in path:
            covered.add((prev, st))
            prev = st
    assert edges == covered


@pytest.mark.db
@pytest.mark.parametrize("path", LEGAL_PATHS, ids=["->".join(p) for p in LEGAL_PATHS])
def test_legal_path_persists_and_writes_events(db, path, monkeypatch):
    from desk.execution import orders

    published = []
    monkeypatch.setattr("desk.events.publish", lambda ev: published.append(ev))
    oid = _new_order()
    for st in path:
        row = orders.transition(oid, st)
        assert row["state"] == st
    assert orders.get_order(oid)["state"] == path[-1]
    evs = orders.order_events(oid)
    assert [e["to_state"] for e in evs] == ["intent", *path]
    assert [e["from_state"] for e in evs] == [None, "intent", *path[:-1]]
    assert all(e["network"] == "paper" for e in evs)
    states = [e.data["state"] for e in published]
    assert states == ["intent", *path]
    assert all(e.type == "order.update" and e.order_id == oid and e.network == "paper" for e in published)


@pytest.mark.db
@pytest.mark.parametrize("src,dst", [
    ("intent", "submitted"), ("intent", "filled"), ("checked", "filled"),
    ("submitted", "checked"), ("acknowledged", "submitted"),
])
def test_illegal_transition_rejected_and_row_untouched(db, src, dst):
    from desk.execution import orders

    oid = _new_order()
    walk = {"intent": [], "checked": ["checked"], "submitted": ["checked", "submitted"],
            "acknowledged": ["checked", "submitted", "acknowledged"]}[src]
    for st in walk:
        orders.transition(oid, st)
    n_events = len(orders.order_events(oid))
    with pytest.raises(IllegalTransition):
        orders.transition(oid, dst)
    assert orders.get_order(oid)["state"] == src
    assert len(orders.order_events(oid)) == n_events


@pytest.mark.db
@pytest.mark.parametrize("terminal", ["filled", "cancelled", "rejected", "expired"])
def test_terminal_states_have_no_exit(db, terminal):
    from desk.execution import orders

    oid = _new_order()
    path = {"filled": ["checked", "submitted", "filled"], "cancelled": ["checked", "cancelled"],
            "rejected": ["rejected"], "expired": ["checked", "submitted", "expired"]}[terminal]
    for st in path:
        orders.transition(oid, st)
    for dst in OrderState:
        with pytest.raises(IllegalTransition):
            orders.transition(oid, dst)


@pytest.mark.db
def test_transition_sets_fields_and_records_payload(db):
    from desk.execution import orders

    oid = _new_order()
    orders.transition(oid, "checked")
    orders.transition(oid, "submitted", submitted_at=orders.now())
    row = orders.transition(oid, "filled", venue_order_id="v1", filled_size=0.001, avg_fill_px=50001.0)
    assert row["venue_order_id"] == "v1" and float(row["filled_size"]) == 0.001
    assert orders.order_events(oid)[-1]["payload"]["venue_order_id"] == "v1"


@pytest.mark.db
def test_transition_rejects_unknown_fields(db):
    from desk.execution import orders

    with pytest.raises(ValueError):
        orders.transition(_new_order(), "checked", state="filled")


@pytest.mark.db
def test_create_order_idempotent_on_cloid(db):
    from desk.execution.orders import create_order

    cloid = "0x" + uuid4().hex
    kw = dict(network="testnet", client_order_id=cloid, kind="entry", symbol="ETH", side="sell", size=0.1,
              order_type="market")
    assert create_order(**kw) == create_order(**kw)


@pytest.mark.db
def test_same_cloid_allowed_on_other_network(db):
    from desk.execution.orders import create_order

    cloid = "0x" + uuid4().hex
    kw = dict(client_order_id=cloid, kind="entry", symbol="ETH", side="sell", size=0.1, order_type="market")
    assert create_order(network="paper", **kw) != create_order(network="testnet", **kw)
