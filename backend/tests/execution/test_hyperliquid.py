import re
import uuid

import pytest

from desk.execution.cloid import cloid_for, is_cloid, new_cloid

HEX = re.compile(r"^0x[0-9a-f]{32}$")


# ---------------- cloid ----------------
def test_new_cloid_format_and_unique():
    ids = {new_cloid() for _ in range(200)}
    assert len(ids) == 200
    assert all(HEX.match(c) for c in ids)


def test_cloid_for_deterministic():
    iid = uuid.uuid4()
    assert cloid_for(iid, "entry") == cloid_for(iid, "entry")
    assert cloid_for(iid, "entry") == cloid_for(str(iid).upper(), "entry")
    assert HEX.match(cloid_for(iid, "entry"))


def test_cloid_for_differs_by_kind_and_intent():
    a, b = uuid.uuid4(), uuid.uuid4()
    assert cloid_for(a, "entry") != cloid_for(a, "stop")
    assert cloid_for(a, "entry") != cloid_for(b, "entry")


def test_cloid_for_validates():
    with pytest.raises(ValueError):
        cloid_for("not-a-uuid", "entry")
    with pytest.raises(ValueError):
        cloid_for(uuid.uuid4(), "")


def test_cloid_accepted_by_sdk():
    from hyperliquid.utils.signing import Cloid

    c = cloid_for(uuid.uuid4(), "tp")
    assert str(Cloid(c)) == c
    assert is_cloid(c) and not is_cloid("0x123")
