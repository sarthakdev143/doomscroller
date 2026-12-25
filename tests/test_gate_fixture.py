from app.clipper.gate_fixture import gate_sum


def test_gate_sum_basic():
    assert gate_sum([1, 2, 3]) == 6


def test_gate_sum_empty():
    assert gate_sum([]) == 0
