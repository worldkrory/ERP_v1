"""Reparto puro (sin base de datos) para la recolección de maquila.

Reglas:
- Cada producto terminado puede declarar de qué lote(s) de pergamino salió.
  Sin declararlo se asume mezcla de todos los lotes de la orden.
- El costo del café de cada lote se reparte SOLO entre los productos que salieron
  de ese lote, según los kilos empacados.
- Los costos compartidos (empaques y costos manuales) se reparten por peso neto.
- La merma de cada lote es lo que entró menos lo empacado; las mermas
  clasificadas por el usuario se descuentan de esa diferencia.
- Todos los repartos cierran exacto: el último elemento absorbe el residuo.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Sequence

ZERO = Decimal("0")
ONE = Decimal("1")
MONEY_QUANTUM = Decimal("0.01")
QUANTITY_QUANTUM = Decimal("0.0001")
PERCENT_QUANTUM = Decimal("0.000001")


class AllocationError(ValueError):
    """Error de reparto: los datos no cierran."""


def split_amount(
    total: Decimal,
    weights: Sequence[Decimal],
    quantum: Decimal,
) -> list[Decimal]:
    """Reparte `total` según `weights`; el último peso positivo absorbe el residuo."""

    total = total.quantize(quantum, rounding=ROUND_HALF_UP)
    weight_sum = sum(weights, ZERO)

    if weight_sum <= ZERO:
        raise AllocationError("No hay pesos positivos para repartir.")

    last = max(index for index, weight in enumerate(weights) if weight > ZERO)
    parts = [ZERO for _ in weights]
    accumulated = ZERO

    for index, weight in enumerate(weights):
        if weight <= ZERO:
            continue

        if index == last:
            parts[index] = total - accumulated
        else:
            part = (total * weight / weight_sum).quantize(
                quantum, rounding=ROUND_DOWN
            )
            parts[index] = part
            accumulated += part

    return parts


def allocate_pickup(
    sources: Sequence[dict[str, Any]],
    outputs: Sequence[dict[str, Any]],
    explicit_wastes: Sequence[dict[str, Any]],
    shared_cost: Decimal,
    *,
    auto_classify_residual: bool = True,
) -> dict[str, Any]:
    """Calcula costos, mermas y linaje de una recolección.

    sources: [{"key": batch_id, "kg": Decimal, "cost": Decimal}]
    outputs: [{"weight": Decimal, "source_keys": tuple | None}]
    explicit_wastes: [{"waste_type": str, "kg": Decimal, "source_key": id | None}]
    """

    if not sources:
        raise AllocationError("La orden no tiene lotes de origen.")

    if not outputs:
        raise AllocationError("Debes registrar al menos un producto empacado.")

    source_count = len(sources)
    output_count = len(outputs)
    keys = [source["key"] for source in sources]
    kg = [Decimal(source["kg"]) for source in sources]

    if len(set(keys)) != source_count:
        raise AllocationError("Hay lotes de origen repetidos.")

    # --- 1. Qué lotes alimentan cada producto -----------------------------
    source_indexes: list[list[int]] = []

    for output in outputs:
        wanted = output.get("source_keys")

        if not wanted:
            source_indexes.append(list(range(source_count)))
            continue

        indexes = []

        for key in wanted:
            if key not in keys:
                raise AllocationError(
                    "Un producto apunta a un lote que no pertenece a la orden."
                )
            indexes.append(keys.index(key))

        source_indexes.append(sorted(set(indexes)))

    # --- 2. Kilos empacados de cada lote en cada producto -----------------
    contribution = [[ZERO] * output_count for _ in range(source_count)]

    for out_index, output in enumerate(outputs):
        weight = Decimal(output["weight"])

        if weight <= ZERO:
            raise AllocationError("Todo producto necesita peso neto positivo.")

        indexes = source_indexes[out_index]
        parts = split_amount(
            weight,
            [kg[index] for index in indexes],
            QUANTITY_QUANTUM,
        )

        for index, part in zip(indexes, parts):
            contribution[index][out_index] = part

    packed = [sum(row, ZERO) for row in contribution]
    residual = [kg[index] - packed[index] for index in range(source_count)]

    for index in range(source_count):
        if packed[index] <= ZERO:
            raise AllocationError(
                f"El lote {keys[index]} no tiene productos asignados."
            )

        if residual[index] < ZERO:
            raise AllocationError(
                f"Los productos asignados al lote {keys[index]} pesan más "
                "que el café entregado de ese lote."
            )

    # --- 3. Mermas ----------------------------------------------------------
    wastes: list[dict[str, Any]] = []
    remaining = list(residual)

    for waste in explicit_wastes:
        if waste.get("source_key") is None:
            continue

        if waste["source_key"] not in keys:
            raise AllocationError("Una merma apunta a un lote que no es de la orden.")

        index = keys.index(waste["source_key"])
        amount = Decimal(waste["kg"])

        if amount > remaining[index]:
            raise AllocationError(
                f"La merma clasificada del lote {keys[index]} supera la "
                "diferencia de kilos de ese lote."
            )

        remaining[index] -= amount
        wastes.append(
            {
                "source_index": index,
                "waste_type": waste["waste_type"],
                "kg": amount,
                "auto": False,
                "notes": waste.get("notes"),
            }
        )

    for waste in explicit_wastes:
        if waste.get("source_key") is not None:
            continue

        amount = Decimal(waste["kg"])

        if sum(remaining, ZERO) <= ZERO:
            raise AllocationError("No hay diferencia de kilos que clasificar.")

        parts = split_amount(amount, remaining, QUANTITY_QUANTUM)

        for index, part in enumerate(parts):
            if part <= ZERO:
                continue

            if part > remaining[index]:
                raise AllocationError(
                    "La merma clasificada supera la diferencia de kilos "
                    f"del lote {keys[index]}."
                )

            remaining[index] -= part
            wastes.append(
                {
                    "source_index": index,
                    "waste_type": waste["waste_type"],
                    "kg": part,
                    "auto": False,
                    "notes": waste.get("notes"),
                }
            )

    for index, amount in enumerate(remaining):
        if amount <= ZERO:
            continue

        if not auto_classify_residual:
            raise AllocationError(
                f"Falta clasificar {amount} kg de diferencia del lote {keys[index]}."
            )

        wastes.append(
            {
                "source_index": index,
                "waste_type": "MERMA_PROCESO",
                "kg": amount,
                "auto": True,
                "notes": (
                    "Diferencia de kilos entre el pergamino entregado y el "
                    "café empacado."
                ),
            }
        )

    # --- 4. Costo del café por producto (solo de sus lotes) ---------------
    coffee_cost = [ZERO] * output_count

    for index in range(source_count):
        parts = split_amount(
            Decimal(sources[index]["cost"]),
            contribution[index],
            MONEY_QUANTUM,
        )

        for out_index, part in enumerate(parts):
            coffee_cost[out_index] += part

    # --- 5. Costos compartidos por peso neto ------------------------------
    weights = [Decimal(output["weight"]) for output in outputs]
    shared_parts = (
        split_amount(shared_cost, weights, MONEY_QUANTUM)
        if shared_cost > ZERO
        else [ZERO] * output_count
    )

    total_cost = [
        coffee_cost[index] + shared_parts[index]
        for index in range(output_count)
    ]

    # --- 6. Linaje: pergamino consumido por cada producto -----------------
    consumed = [[ZERO] * output_count for _ in range(source_count)]

    for index in range(source_count):
        parts = split_amount(kg[index], contribution[index], QUANTITY_QUANTUM)

        for out_index, part in enumerate(parts):
            consumed[index][out_index] = part

    lineage: list[dict[str, Any]] = []

    for out_index in range(output_count):
        column = [consumed[index][out_index] for index in range(source_count)]

        if sum(column, ZERO) <= ZERO:
            continue

        shares = split_amount(ONE, column, PERCENT_QUANTUM)

        for index in range(source_count):
            if column[index] <= ZERO:
                continue

            lineage.append(
                {
                    "source_index": index,
                    "output_index": out_index,
                    "kg_consumed": column[index],
                    "contribution_pct": shares[index],
                }
            )

    per_source = [
        {
            "key": keys[index],
            "kg_in": kg[index],
            "kg_packed": packed[index],
            "kg_waste": kg[index] - packed[index],
            "yield_pct": packed[index] / kg[index] if kg[index] > ZERO else ZERO,
            "coffee_cost": Decimal(sources[index]["cost"]),
        }
        for index in range(source_count)
    ]

    return {
        "source_indexes": source_indexes,
        "per_source": per_source,
        "wastes": wastes,
        "coffee_cost": coffee_cost,
        "shared_cost": shared_parts,
        "total_cost": total_cost,
        "lineage": lineage,
    }
