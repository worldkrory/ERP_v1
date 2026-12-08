"""Reglas puras del reempaque (sin base de datos): bolsa grande -> bolsas pequeñas.

Orden de las reglas:
1. Se arman las bolsas pedidas. Los gramos que sobran no pueden alcanzar para otra
   bolsa de la presentación más pequeña disponible.
2. El sobrante se convierte en muestras (si existe el producto de muestra) y lo que
   no da para una muestra es merma.
3. Todo el costo (bolsa grande, etiqueta, insumos) lo absorben las unidades nuevas,
   repartido por gramos. La merma no lleva costo.
"""
from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

RETAIL_SIZES: tuple[int, ...] = (250, 340)
SAMPLE_GRAMS = 30
MONEY = Decimal("0.01")


class RepackError(ValueError):
    """Error de dominio del reempaque."""


@dataclass(frozen=True)
class RepackPlan:
    bags: int
    source_grams: int
    total_grams: int
    counts: dict
    used_grams: int
    leftover_grams: int
    samples: int
    waste_grams: int
    output_grams: int


def plan_repack(*, bags, source_grams, counts, available_sizes, sample_available,
                sample_grams=SAMPLE_GRAMS) -> RepackPlan:
    if not isinstance(bags, int) or bags <= 0:
        raise RepackError("Indica cuántas bolsas grandes vas a abrir (un número entero mayor que cero).")
    if source_grams <= 0:
        raise RepackError("La bolsa de origen no tiene gramaje definido.")
    if not available_sizes:
        raise RepackError("No hay ninguna presentación de destino creada en el catálogo.")

    clean = {}
    for grams, units in counts.items():
        if not isinstance(units, int) or units < 0:
            raise RepackError(f"La cantidad de bolsas de {grams} g debe ser un entero de cero o más.")
        if units and grams not in available_sizes:
            raise RepackError(f"No existe el producto de {grams} g: créalo en el catálogo antes de usarlo.")
        if units:
            clean[grams] = units
    if not clean:
        raise RepackError("Indica cuántas bolsas pequeñas vas a obtener.")

    total = bags * source_grams
    used = sum(grams * units for grams, units in clean.items())
    left = total - used
    if left < 0:
        raise RepackError(
            f"Pides {used} g y las bolsas abiertas solo tienen {total} g. Reduce unidades o abre más bolsas."
        )
    smallest = min(available_sizes)
    if left >= smallest:
        raise RepackError(
            f"Sobran {left} g: alcanza para {left // smallest} bolsa(s) más de {smallest} g. "
            "Agrégalas para no dejar café sin empacar."
        )
    samples = left // sample_grams if sample_available else 0
    waste = left - samples * sample_grams
    return RepackPlan(bags, source_grams, total, clean, used, left, samples, waste,
                      used + samples * sample_grams)


def allocate_cost(total_cost: Decimal, rows):
    """rows: [(key, grams, units)] -> {key: costo}. Reparte por gramos y cuadra al centavo."""
    total_cost = Decimal(total_cost).quantize(MONEY, rounding=ROUND_HALF_UP)
    grams_sum = sum(Decimal(g) for _, g, _ in rows)
    if grams_sum <= 0:
        raise RepackError("No hay gramos de salida sobre los cuales repartir el costo.")
    result = {k: (total_cost * Decimal(g) / grams_sum).quantize(MONEY, rounding=ROUND_HALF_UP)
              for k, g, _ in rows}
    diff = total_cost - sum(result.values())
    if diff:
        biggest = max(rows, key=lambda r: r[1])[0]
        result[biggest] += diff
    return result
