from decimal import Decimal

import pytest

from app.maquila.repack_domain import RepackError, allocate_cost, plan_repack

SIZES = (250, 340)


def plan(counts, bags=1, sizes=SIZES, sample=True):
    return plan_repack(bags=bags, source_grams=2500, counts=counts,
                       available_sizes=sizes, sample_available=sample)


def test_siete_de_340_deja_cuatro_muestras():
    p = plan({340: 7})
    assert (p.leftover_grams, p.samples, p.waste_grams) == (120, 4, 0)


def test_sobrante_mixto_muestra_y_merma():
    p = plan({340: 5, 250: 3})
    assert (p.leftover_grams, p.samples, p.waste_grams) == (50, 1, 20)


def test_exacto_sin_sobrante():
    p = plan({250: 10})
    assert (p.leftover_grams, p.samples, p.waste_grams) == (0, 0, 0)


def test_sobrante_alcanza_para_otra_bolsa():
    with pytest.raises(RepackError, match="alcanza para 1 bolsa"):
        plan({340: 6})


def test_solo_340_existe_y_se_pide_250():
    with pytest.raises(RepackError, match="No existe el producto de 250"):
        plan({250: 2}, sizes=(340,))


def test_sin_producto_muestra_todo_es_merma():
    p = plan({340: 7}, sample=False)
    assert (p.samples, p.waste_grams) == (0, 120)


def test_excede_gramos():
    with pytest.raises(RepackError, match="solo tienen"):
        plan({340: 8})


def test_varias_bolsas_grandes():
    p = plan({340: 14}, bags=2)
    assert (p.total_grams, p.leftover_grams, p.samples) == (5000, 240, 8)


def test_cantidades_invalidas():
    with pytest.raises(RepackError):
        plan({340: -1})
    with pytest.raises(RepackError):
        plan({})


def test_costo_cuadra_al_centavo():
    rows = [("a", 2040, 6), ("b", 250, 1), ("m", 90, 3)]
    out = allocate_cost(Decimal("100000.01"), rows)
    assert sum(out.values()) == Decimal("100000.01")
    assert out["a"] > out["b"] > Decimal(0)
