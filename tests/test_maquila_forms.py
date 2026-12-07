"""Pruebas de lectura de formularios de maquila. No usan base de datos."""
from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from werkzeug.datastructures import MultiDict

from app.maquila.forms import (
    COL_TZ,
    FormError,
    choices,
    parse_pickup,
    row_groups,
    to_decimal,
)


def _now_local(delta_minutes: int = 0) -> str:
    return (datetime.now(COL_TZ) + timedelta(minutes=delta_minutes)).strftime("%Y-%m-%dT%H:%M")


def _pickup_form(**extra) -> MultiDict:
    data = [
        ("picked_up_at", _now_local()),
        ("destination_location_id", "2"),
        ("outputs-0-product_id", "35"),
        ("outputs-0-quantity", "10"),
        ("outputs-0-net_weight_kg", "3.4"),
        ("outputs-0-batch_code", "L1"),
        ("outputs-0-origin", "199"),
        ("outputs-1-product_id", "34"),
        ("outputs-1-quantity", "6"),
        ("outputs-1-net_weight_kg", "2,04"),
        ("outputs-1-batch_code", "L2"),
        ("supplies-0-stock", "39:7:2"),
        ("supplies-0-quantity", "16"),
        ("supplies-1-stock", "67::2"),
        ("supplies-1-quantity", "16"),
        ("costs-0-description", "Maquila"),
        ("costs-0-amount", "50000"),
        ("auto_classify_residual", "on"),
    ]
    form = MultiDict(data)
    for key, value in extra.items():
        form[key] = value
    return form


def test_to_decimal_acepta_coma_y_rechaza_exceso_de_decimales():
    assert to_decimal("2,04", "peso") == Decimal("2.04")
    with pytest.raises(FormError):
        to_decimal("1.00001", "peso")
    with pytest.raises(FormError):
        to_decimal("0", "peso")
    with pytest.raises(FormError):
        to_decimal("", "peso")


def test_row_groups_agrupa_por_indice():
    rows = row_groups(_pickup_form(), "outputs")
    assert len(rows) == 2
    assert rows[0]["origin"] == ["199"]


def test_choices_normaliza_listas_y_diccionarios():
    assert choices({"A": 1, "B": 2}) == ["A", "B"]
    assert choices(["X"]) == ["X"]
    assert choices([("P", "Producto")]) == ["P"]


def test_parse_pickup_lee_salidas_insumos_y_costos():
    request = parse_pickup(_pickup_form(), source_batch_ids={199})
    assert [o.quantity for o in request.outputs] == [Decimal("10"), Decimal("6")]
    assert request.outputs[0].source_batch_ids == (199,)
    assert request.outputs[1].source_batch_ids == ()
    assert request.outputs[1].net_weight_kg == Decimal("2.04")
    assert request.supplies[0].batch_id == 7
    assert request.supplies[1].batch_id is None
    assert request.manual_costs[0].amount == Decimal("50000")
    assert request.auto_classify_residual is True


def test_parse_pickup_rechaza_origen_ajeno_a_la_orden():
    form = _pickup_form()
    form.add("outputs-0-origin", "999")
    with pytest.raises(FormError):
        parse_pickup(form, source_batch_ids={199})


def test_parse_pickup_rechaza_fecha_futura_y_falta_de_productos():
    with pytest.raises(FormError):
        parse_pickup(_pickup_form(picked_up_at=_now_local(24 * 60)), source_batch_ids={199})
    vacio = MultiDict([("picked_up_at", _now_local()), ("destination_location_id", "2")])
    with pytest.raises(FormError):
        parse_pickup(vacio, source_batch_ids={199})
