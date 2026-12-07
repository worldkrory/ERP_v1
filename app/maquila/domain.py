from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

QUANT = Decimal("0.0001")


def decimal_value(value):
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Cantidad o costo inválido.")
    if not d.is_finite() or d <= 0:
        raise ValueError("El valor debe ser finito y mayor que cero.")
    return d


def business_due(start, days):
    # Solo lunes a viernes. No descuenta festivos.
    result = start
    for _ in range(days):
        result += timedelta(days=1)
        while result.weekday() >= 5:
            result += timedelta(days=1)
    return result


def plan_presentations(weight, presentations):
    """Reparte el café esperado entre presentaciones.

    presentations: lista de (unidades | None, gramos por unidad).
    Las filas con unidades fijas se reservan primero; la fila con unidades None
    («el resto») recibe las unidades completas que quepan en lo que sobra.
    weight puede ser None cuando no hay historial comparable.
    """
    if not presentations:
        raise ValueError("Indica al menos una presentación.")
    if sum(1 for units, _ in presentations if units is None) > 1:
        raise ValueError("Solo una presentación puede quedar como «el resto».")

    fixed_kg = Decimal(0)
    for units, grams in presentations:
        if grams <= 0:
            raise ValueError("Los gramos por unidad deben ser mayores que cero.")
        if units is not None:
            fixed_kg += Decimal(units) * grams / 1000

    remaining = None
    over_kg = Decimal(0)
    if weight is not None:
        remaining = weight - fixed_kg
        if remaining < 0:
            over_kg, remaining = -remaining, Decimal(0)

    lines = []
    has_rest = False
    leftover = remaining
    for units, grams in presentations:
        if units is not None:
            kg = Decimal(units) * grams / 1000
            lines.append({"units": int(units), "grams": str(grams), "kg": str(kg.quantize(QUANT)), "is_rest": False})
            continue
        has_rest = True
        if remaining is None:
            lines.append({"units": None, "grams": str(grams), "kg": None, "is_rest": True})
        else:
            rest_units = int(remaining * 1000 / grams)
            kg = Decimal(rest_units) * grams / 1000
            leftover = remaining - kg
            lines.append({"units": rest_units, "grams": str(grams), "kg": str(kg.quantize(QUANT)), "is_rest": True})

    return {
        "lines": lines,
        "fixed_kg": str(fixed_kg.quantize(QUANT)),
        "over_kg": str(over_kg.quantize(QUANT)),
        "unassigned_kg": None if leftover is None else str(leftover.quantize(QUANT)),
        "has_rest": has_rest,
    }


def forecast(kg, history, presentations, quote=None):
    valid = [r for r in history if Decimal(str(r["input"])) > 0 and
             0 < Decimal(str(r["output"])) <= Decimal(str(r["input"]))]
    total_in = sum((Decimal(str(r["input"])) for r in valid), Decimal(0))
    total_out = sum((Decimal(str(r["output"])) for r in valid), Decimal(0))
    ratio = total_out / total_in if total_in else None
    weight = kg * ratio if ratio is not None else None
    plan = plan_presentations(weight, presentations)
    return {
        "n": len(valid),
        "yield": str(ratio) if ratio is not None else None,
        "kg": str(weight) if weight is not None else None,
        "plan": plan,
        "maquila_quote": str(quote) if quote is not None else None,
        "basis": "Solo pesos de ejecuciones del mismo proceso y maquilador; no estima empaques ni margen.",
    }
