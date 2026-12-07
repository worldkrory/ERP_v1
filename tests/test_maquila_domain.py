"""Pruebas del reparto de presentaciones del pronóstico. No usan base de datos."""
from decimal import Decimal

import pytest

from app.maquila.domain import forecast, plan_presentations

D = Decimal
CINCO_LB = D("2267.96")


def test_dos_bolsas_de_cinco_libras_y_el_resto_en_340():
    plan = plan_presentations(D("5.44"), [(2, CINCO_LB), (None, D("340"))])
    fijas, resto = plan["lines"]
    assert fijas["units"] == 2 and fijas["kg"] == "4.5359"
    assert resto["is_rest"] and resto["units"] == 2  # (5.44 - 4.53592) kg = 0.90408 kg -> 2 bolsas de 340 g
    assert D(plan["unassigned_kg"]) == D("0.2241")


def test_sin_fila_de_resto_el_sobrante_queda_sin_asignar():
    plan = plan_presentations(D("5.44"), [(10, D("340"))])
    assert plan["has_rest"] is False
    assert D(plan["unassigned_kg"]) == D("2.04")


def test_unidades_fijas_que_superan_el_cafe_esperado():
    plan = plan_presentations(D("3"), [(2, CINCO_LB), (None, D("340"))])
    assert D(plan["over_kg"]) > 0
    assert plan["lines"][1]["units"] == 0


def test_sin_historial_no_inventa_unidades_del_resto():
    plan = plan_presentations(None, [(2, CINCO_LB), (None, D("340"))])
    assert plan["lines"][1]["units"] is None
    assert plan["unassigned_kg"] is None
    assert plan["fixed_kg"] == "4.5359"


def test_solo_una_fila_puede_ser_el_resto():
    with pytest.raises(ValueError):
        plan_presentations(D("5"), [(None, D("340")), (None, D("250"))])


def test_forecast_usa_el_rendimiento_historico():
    historia = [{"input": "10", "output": "5.44"}]
    resultado = forecast(D("10"), historia, [(2, CINCO_LB), (None, D("340"))])
    assert resultado["kg"] == "5.44"
    assert resultado["plan"]["lines"][1]["units"] == 2
