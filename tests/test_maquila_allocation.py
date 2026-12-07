"""Pruebas del reparto puro de maquila (no requieren base de datos).

Ejecutar:  python -m pytest tests/test_maquila_allocation.py
"""

from decimal import Decimal as D

import pytest

from app.services.maquila_allocation import AllocationError, allocate_pickup, split_amount


def test_split_closes_exactly():
    parts = split_amount(D("100.00"), [D("1"), D("1"), D("1")], D("0.01"))
    assert sum(parts) == D("100.00")


def test_cost_follows_the_source_lot():
    # Tres lotes de 11,5 kg con precios muy distintos (caso de la orden 100).
    sources = [
        {"key": 134, "kg": D("11.5"), "cost": D("230000.00")},   # Castillo
        {"key": 67, "kg": D("11.5"), "cost": D("223890.63")},    # Bourbon Rosado
        {"key": 72, "kg": D("11.5"), "cost": D("471500.00")},    # Gesha
    ]
    outputs = [
        {"weight": D("2.72"), "source_keys": (67,)},
        {"weight": D("4.54"), "source_keys": (67,)},
        {"weight": D("2.72"), "source_keys": (134,)},
        {"weight": D("4.54"), "source_keys": (134,)},
        {"weight": D("5.50"), "source_keys": (72,)},
    ]
    result = allocate_pickup(sources, outputs, [], D("200000.00"))

    totals = result["total_cost"]
    assert sum(totals) == D("230000.00") + D("223890.63") + D("471500.00") + D("200000.00")

    # El Gesha (5,5 kg) debe costar más por kilo que el Castillo (7,26 kg).
    gesha_per_kg = totals[4] / D("5.50")
    castillo_per_kg = (totals[2] + totals[3]) / D("7.26")
    assert gesha_per_kg > castillo_per_kg

    assert {item["key"] for item in result["per_source"]} == {134, 67, 72}
    assert all(item["kg_waste"] >= 0 for item in result["per_source"])


def test_blend_outputs_share_all_sources():
    sources = [
        {"key": 1, "kg": D("10"), "cost": D("208000.00")},
        {"key": 2, "kg": D("10"), "cost": D("350000.00")},
    ]
    outputs = [{"weight": D("6"), "source_keys": None}, {"weight": D("6"), "source_keys": ()}]
    result = allocate_pickup(sources, outputs, [], D("0"))
    assert sum(result["total_cost"]) == D("558000.00")
    assert result["total_cost"][0] == result["total_cost"][1]
    assert len(result["lineage"]) == 4


def test_waste_is_the_difference_per_lot():
    sources = [{"key": 1, "kg": D("11.5"), "cost": D("230000.00")}]
    outputs = [{"weight": D("7.26"), "source_keys": None}]
    result = allocate_pickup(sources, outputs, [], D("0"))
    assert result["wastes"][0]["kg"] == D("4.2400")
    assert result["wastes"][0]["waste_type"] == "MERMA_PROCESO"
    assert result["wastes"][0]["auto"] is True


def test_explicit_waste_is_discounted_from_the_difference():
    sources = [{"key": 1, "kg": D("10"), "cost": D("100000.00")}]
    outputs = [{"weight": D("6"), "source_keys": None}]
    wastes = [{"waste_type": "PASILLA", "kg": D("1.5"), "source_key": None}]
    result = allocate_pickup(sources, outputs, wastes, D("0"))
    by_type = {item["waste_type"]: item["kg"] for item in result["wastes"]}
    assert by_type["PASILLA"] == D("1.5000")
    assert by_type["MERMA_PROCESO"] == D("2.5000")


def test_outputs_heavier_than_delivered_are_rejected():
    sources = [{"key": 1, "kg": D("5"), "cost": D("100000.00")}]
    outputs = [{"weight": D("6"), "source_keys": None}]
    with pytest.raises(AllocationError):
        allocate_pickup(sources, outputs, [], D("0"))


def test_source_without_outputs_is_rejected():
    sources = [
        {"key": 1, "kg": D("5"), "cost": D("100000.00")},
        {"key": 2, "kg": D("5"), "cost": D("100000.00")},
    ]
    outputs = [{"weight": D("3"), "source_keys": (1,)}]
    with pytest.raises(AllocationError):
        allocate_pickup(sources, outputs, [], D("0"))


def test_unclassified_difference_can_be_blocked():
    sources = [{"key": 1, "kg": D("10"), "cost": D("100000.00")}]
    outputs = [{"weight": D("6"), "source_keys": None}]
    with pytest.raises(AllocationError):
        allocate_pickup(sources, outputs, [], D("0"), auto_classify_residual=False)
