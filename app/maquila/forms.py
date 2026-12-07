"""Lectura y validación de los formularios de maquila.

Convierte lo que envía el navegador en las solicitudes del servicio
(app/services/maquila_service.py). No contiene lógica de negocio ni escribe en la base.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app.maquila.domain import business_due
from app.models.batch import Batch
from app.models.inventory import InventoryLocation
from app.models.product import Product
from app.models.unit import UnitOfMeasure
from app.services.maquila_service import (
    MaquilaCostRequest,
    MaquilaDeliveryRequest,
    MaquilaOutputRequest,
    MaquilaPickupRequest,
    MaquilaSupplyRequest,
    MaquilaWasteRequest,
)
from app.services.production_service import ProductionSourcePreviewRequest

COL_TZ = timezone(timedelta(hours=-5))
MAX_LOTS = 20
MAX_PRESENTATIONS = 8


class FormError(ValueError):
    """Dato del formulario inválido, con mensaje listo para el usuario."""


# ---------------------------------------------------------------------------
# Lectura de campos
# ---------------------------------------------------------------------------


def to_decimal(value, label: str, *, places: int = 4) -> Decimal:
    raw = (value or "").strip()
    if not raw:
        raise FormError(f"Indica {label}.")
    if "," in raw and "." not in raw:
        raw = raw.replace(",", ".")
    try:
        number = Decimal(raw)
    except InvalidOperation:
        raise FormError(f"El campo «{label}» debe ser un número.") from None
    if not number.is_finite() or number <= 0:
        raise FormError(f"El campo «{label}» debe ser mayor que cero.")
    if number != number.quantize(Decimal(1).scaleb(-places)):
        raise FormError(f"El campo «{label}» admite máximo {places} decimales.")
    return number


def to_int(value, label: str) -> int:
    raw = (value or "").strip()
    if not raw:
        raise FormError(f"Selecciona {label}.")
    try:
        return int(raw)
    except ValueError:
        raise FormError(f"El valor de «{label}» no es válido.") from None


def to_optional_int(value, label: str) -> int | None:
    return to_int(value, label) if (value or "").strip() else None


def to_date(value, label: str) -> date:
    try:
        return date.fromisoformat((value or "").strip())
    except ValueError:
        raise FormError(f"El campo «{label}» debe ser una fecha válida.") from None


def to_local_datetime(value, label: str) -> datetime:
    try:
        parsed = datetime.fromisoformat((value or "").strip())
    except ValueError:
        raise FormError(f"El campo «{label}» debe tener fecha y hora válidas.") from None
    return parsed.replace(tzinfo=COL_TZ) if parsed.tzinfo is None else parsed


def row_groups(form, prefix: str) -> list[dict[str, list[str]]]:
    """Agrupa campos como outputs-0-product_id en filas ordenadas por índice."""
    rows: dict[int, dict[str, list[str]]] = {}
    for key, values in form.lists():
        parts = key.split("-", 2)
        if len(parts) != 3 or parts[0] != prefix or not parts[1].isdigit():
            continue
        rows.setdefault(int(parts[1]), {})[parts[2]] = list(values)
    return [rows[index] for index in sorted(rows)]


def first(row: dict[str, list[str]], attr: str) -> str:
    values = row.get(attr) or [""]
    return (values[0] or "").strip()


def choices(source) -> list[str]:
    """Normaliza listas o diccionarios de constantes a una lista de códigos."""
    if isinstance(source, dict):
        return [str(key) for key in source]
    result = []
    for item in source:
        result.append(str(item if isinstance(item, str) else item[0]))
    return result


# ---------------------------------------------------------------------------
# Fase 1: entrega
# ---------------------------------------------------------------------------


def parse_presentations(form) -> tuple[tuple[int | None, Decimal], ...]:
    """Lee las presentaciones previstas: (unidades | None = «el resto», gramos por unidad)."""
    units_raw, grams_raw = form.getlist("pres_units"), form.getlist("pres_grams")
    if len(units_raw) != len(grams_raw):
        raise FormError("Hay presentaciones incompletas.")
    result: list[tuple[int | None, Decimal]] = []
    for index, (units, grams) in enumerate(zip(units_raw, grams_raw), start=1):
        if not units.strip() and not grams.strip():
            continue
        parsed_grams = to_decimal(grams, f"gramos por unidad de la presentación #{index}", places=2)
        parsed_units = (
            int(to_decimal(units, f"unidades de la presentación #{index}", places=0))
            if units.strip()
            else None
        )
        result.append((parsed_units, parsed_grams))
    if not result:
        raise FormError("Indica al menos una presentación.")
    if len(result) > MAX_PRESENTATIONS:
        raise FormError(f"Máximo {MAX_PRESENTATIONS} presentaciones.")
    if sum(1 for units, _ in result if units is None) > 1:
        raise FormError(
            "Solo una presentación puede quedar como «el resto»: deja vacías las unidades en una sola fila."
        )
    return tuple(result)


def describe_presentations(presentations) -> str:
    parts = []
    for units, grams in presentations:
        label = "el resto" if units is None else str(units)
        parts.append(f"{label} × {grams.normalize():f} g")
    return ", ".join(parts)


@dataclass(frozen=True)
class DeliveryForm:
    request: MaquilaDeliveryRequest
    delivered_on: date
    due_on: date
    days: int
    presentations: tuple[tuple[int | None, Decimal], ...]
    quote: Decimal | None
    total_kg: Decimal


def parse_delivery(form, session, *, number: str) -> DeliveryForm:
    origin_id = to_int(form.get("origin_id"), "la bodega de origen")
    processor_location_id = to_int(form.get("processor_id"), "la ubicación del maquilador")
    process_id = to_int(form.get("process_id"), "el servicio")
    delivered_on = to_date(form.get("delivered_on"), "fecha de entrega")
    if delivered_on > date.today():
        raise FormError("La entrega debe haber ocurrido; no se aceptan entregas futuras.")

    try:
        days = int(form.get("days") or "5")
    except ValueError:
        raise FormError("El plazo debe ser un número de días.") from None
    if not 1 <= days <= 60:
        raise FormError("El plazo debe ser de 1 a 60 días de lunes a viernes.")

    presentations = parse_presentations(form)
    quote = (
        to_decimal(form.get("quote"), "cotización de maquila", places=2)
        if (form.get("quote") or "").strip()
        else None
    )

    origin = session.get(InventoryLocation, origin_id)
    if not origin or not origin.is_active or origin.location_type != "WAREHOUSE":
        raise FormError("Selecciona una bodega de origen activa.")
    processor = session.get(InventoryLocation, processor_location_id)
    if (
        not processor
        or not processor.is_active
        or processor.location_type != "PROCESSOR"
        or not processor.party_id
    ):
        raise FormError("La ubicación del maquilador debe ser PROCESSOR, activa y con tercero asociado.")

    kg_unit = session.scalar(select(UnitOfMeasure).where(UnitOfMeasure.code == "KG"))
    if not kg_unit:
        raise FormError("No existe la unidad KG.")

    batch_ids, weights = form.getlist("batch_id"), form.getlist("kg")
    if len(batch_ids) != len(weights):
        raise FormError("Hay líneas de café incompletas.")

    lines: list[tuple[int, Decimal]] = []
    for batch_id, weight in zip(batch_ids, weights):
        if not batch_id and not weight:
            continue
        lines.append(
            (to_int(batch_id, "el lote"), to_decimal(weight, "kilogramos"))
        )
    if not lines or len(lines) > MAX_LOTS or len({b for b, _ in lines}) != len(lines):
        raise FormError(f"Indica entre 1 y {MAX_LOTS} lotes distintos, sin repetir.")

    sources = []
    for batch_id, kg in lines:
        batch = session.get(Batch, batch_id)
        product = session.get(Product, batch.product_id) if batch else None
        if not batch or batch.status != "ACTIVE" or not product or not product.is_active:
            raise FormError("Un lote no existe o no está activo.")
        if (
            product.product_kind != "RAW_MATERIAL"
            or batch.unit_id != kg_unit.id
            or product.base_unit_id != kg_unit.id
        ):
            raise FormError(
                "Esta entrega admite materia prima registrada en KG. No se asumen conversiones."
            )
        sources.append(
            ProductionSourcePreviewRequest(
                product_id=product.id,
                batch_id=batch.id,
                location_id=origin.id,
                quantity=kg,
                unit_id=kg_unit.id,
                quantity_base=kg,
            )
        )

    due_on = business_due(delivered_on, days)
    notes_parts = [f"Plazo previsto: {due_on.isoformat()} ({days} días, lunes a viernes sin festivos)."]
    notes_parts.append(f"Presentaciones previstas: {describe_presentations(presentations)}.")
    if quote is not None:
        notes_parts.append(f"Cotización de maquila: {quote} COP.")
    free_notes = (form.get("notes") or "").strip()[:1000]
    if free_notes:
        notes_parts.append(free_notes)

    request = MaquilaDeliveryRequest(
        order_number=number,
        process_id=process_id,
        executor_party_id=processor.party_id,
        delivered_at=datetime.combine(delivered_on, time.min, tzinfo=COL_TZ),
        sources=tuple(sources),
        processor_location_id=processor.id,
        document_number=(form.get("reference") or "").strip()[:120] or None,
        notes=" ".join(notes_parts),
    )
    return DeliveryForm(
        request=request,
        delivered_on=delivered_on,
        due_on=due_on,
        days=days,
        presentations=presentations,
        quote=quote,
        total_kg=sum((kg for _, kg in lines), Decimal(0)),
    )


# ---------------------------------------------------------------------------
# Fase 2: recolección
# ---------------------------------------------------------------------------


def parse_pickup(form, *, source_batch_ids: set[int]) -> MaquilaPickupRequest:
    picked_up_at = to_local_datetime(form.get("picked_up_at"), "fecha de recolección")
    if picked_up_at > datetime.now(COL_TZ) + timedelta(minutes=5):
        raise FormError("La recolección debe haber ocurrido; no se aceptan fechas futuras.")
    destination_id = to_int(form.get("destination_location_id"), "la bodega de destino")

    outputs = []
    for index, row in enumerate(row_groups(form, "outputs"), start=1):
        if not first(row, "product_id") and not first(row, "quantity"):
            continue
        origins = []
        for raw in row.get("origin", []):
            batch_id = to_int(raw, f"el lote de origen del producto #{index}")
            if batch_id not in source_batch_ids:
                raise FormError(f"El lote de origen del producto #{index} no pertenece a esta orden.")
            origins.append(batch_id)
        code = first(row, "batch_code")
        if not code:
            raise FormError(f"Indica el código de lote del producto #{index}.")
        outputs.append(
            MaquilaOutputRequest(
                product_id=to_int(first(row, "product_id"), f"el producto #{index}"),
                quantity=to_decimal(first(row, "quantity"), f"unidades del producto #{index}"),
                net_weight_kg=to_decimal(first(row, "net_weight_kg"), f"peso neto del producto #{index}"),
                batch_code=code[:60],
                source_batch_ids=tuple(origins),
                notes=first(row, "notes") or None,
            )
        )
    if not outputs:
        raise FormError("Debes registrar al menos un producto empacado.")

    supplies = []
    for index, row in enumerate(row_groups(form, "supplies"), start=1):
        if not first(row, "stock") and not first(row, "quantity"):
            continue
        stock = first(row, "stock").split(":")
        if len(stock) != 3:
            raise FormError(f"Selecciona el insumo #{index}.")
        supplies.append(
            MaquilaSupplyRequest(
                product_id=to_int(stock[0], f"el insumo #{index}"),
                batch_id=to_optional_int(stock[1], f"el lote del insumo #{index}"),
                location_id=to_int(stock[2], f"la bodega del insumo #{index}"),
                quantity=to_decimal(first(row, "quantity"), f"cantidad del insumo #{index}"),
            )
        )

    wastes = []
    for index, row in enumerate(row_groups(form, "wastes"), start=1):
        if not first(row, "quantity_kg"):
            continue
        batch_id = to_optional_int(first(row, "source_batch_id"), f"el lote de la merma #{index}")
        if batch_id is not None and batch_id not in source_batch_ids:
            raise FormError(f"El lote de la merma #{index} no pertenece a esta orden.")
        wastes.append(
            MaquilaWasteRequest(
                waste_type=first(row, "waste_type") or "PROCESS_WASTE",
                quantity_kg=to_decimal(first(row, "quantity_kg"), f"kilos de la merma #{index}"),
                source_batch_id=batch_id,
                notes=first(row, "notes") or None,
            )
        )

    costs = []
    for index, row in enumerate(row_groups(form, "costs"), start=1):
        if not first(row, "amount"):
            continue
        description = first(row, "description")
        if not description:
            raise FormError(f"Describe el costo #{index}.")
        costs.append(
            MaquilaCostRequest(
                cost_type=first(row, "cost_type") or "OTHER",
                description=description[:200],
                amount=to_decimal(first(row, "amount"), f"monto del costo #{index}", places=2),
                supplier_party_id=to_optional_int(first(row, "supplier_party_id"), f"el proveedor del costo #{index}"),
                supplier_document_number=first(row, "supplier_document_number")[:60] or None,
            )
        )

    return MaquilaPickupRequest(
        picked_up_at=picked_up_at,
        destination_location_id=destination_id,
        outputs=tuple(outputs),
        wastes=tuple(wastes),
        supplies=tuple(supplies),
        manual_costs=tuple(costs),
        auto_classify_residual=form.get("auto_classify_residual") == "on",
        notes=(form.get("notes") or "").strip()[:1000] or None,
    )
