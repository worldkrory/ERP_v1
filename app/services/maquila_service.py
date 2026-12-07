"""Maquila en dos fases: entrega del pergamino y recolección del café empacado.

Fase 1 (entrega): el pergamino sale del inventario, la orden queda EN PROCESO
y la ejecución EXTERNAL queda ENVIADA (café en poder del maquilador).
Fase 2 (recolección): se registran kilos empacados, productos, empaques,
mermas y costos; se crean los lotes hijos, el inventario y el rendimiento.

Las funciones no hacen commit ni rollback: la ruta controla la transacción.
No modifica ni reemplaza confirm_production (sigue sirviendo para históricos).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.batch import Batch, BatchLineage
from app.models.inventory import InventoryBalance, InventoryLocation
from app.models.party import Party
from app.models.product import Product
from app.models.production import (
    PRODUCTION_COST_TYPES,
    WASTE_TYPES,
    ProcessExecution,
    ProductionCost,
    ProductionInput,
    ProductionOrder,
    ProductionOutput,
    ProductionProcess,
    ProductionWaste,
)
from app.services.inventory_service import (
    InventoryError,
    create_production_input_movement,
    create_production_output_movement,
    get_available_quantity,
)
from app.services.maquila_allocation import (
    AllocationError,
    MONEY_QUANTUM,
    PERCENT_QUANTUM,
    QUANTITY_QUANTUM,
    ZERO,
    allocate_pickup,
)
from app.services.production_service import (
    ProductionPreviewRequest,
    ProductionPreviewValidationError,
    ProductionSourcePreviewRequest,
    _common_batch_origin,
    _resolve_production_sources,
    _validate_output_product,
)

HUNDRED = Decimal("100")
OUTPUT_KINDS = ("MAIN", "BYPRODUCT", "REWORK")


class MaquilaError(ValueError):
    """Error de dominio de la maquila en dos fases."""


# ---------------------------------------------------------------------------
# Solicitudes
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class MaquilaDeliveryRequest:
    """Fase 1: pergamino entregado al maquilador."""

    order_number: str
    process_id: int
    executor_party_id: int
    delivered_at: datetime
    sources: tuple[ProductionSourcePreviewRequest, ...]
    processor_location_id: int | None = None
    document_number: str | None = None
    humidity_by_batch: dict[int, Decimal] = field(default_factory=dict)
    currency: str = "COP"
    notes: str | None = None


@dataclass(frozen=True)
class MaquilaOutputRequest:
    """Producto empacado recibido. Sin lotes de origen = mezcla de todos."""

    product_id: int
    quantity: Decimal
    net_weight_kg: Decimal
    batch_code: str
    source_batch_ids: tuple[int, ...] = ()
    output_kind: str = "MAIN"
    notes: str | None = None


@dataclass(frozen=True)
class MaquilaWasteRequest:
    """Merma clasificada en kilos. Sin lote = se reparte entre los lotes."""

    waste_type: str
    quantity_kg: Decimal
    source_batch_id: int | None = None
    notes: str | None = None


@dataclass(frozen=True)
class MaquilaSupplyRequest:
    """Empaque o insumo usado: bolsas, etiquetas, stickers."""

    product_id: int
    location_id: int
    quantity: Decimal
    batch_id: int | None = None
    notes: str | None = None


@dataclass(frozen=True)
class MaquilaCostRequest:
    """Costo manual: maquila (OTHER con el maquilador como proveedor), transporte, etc."""

    cost_type: str
    description: str
    amount: Decimal
    supplier_party_id: int | None = None
    supplier_document_number: str | None = None
    occurred_on: date | None = None
    notes: str | None = None


@dataclass(frozen=True)
class MaquilaPickupRequest:
    """Fase 2: café empacado recogido."""

    picked_up_at: datetime
    destination_location_id: int
    outputs: tuple[MaquilaOutputRequest, ...]
    wastes: tuple[MaquilaWasteRequest, ...] = ()
    supplies: tuple[MaquilaSupplyRequest, ...] = ()
    manual_costs: tuple[MaquilaCostRequest, ...] = ()
    auto_classify_residual: bool = True
    notes: str | None = None


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def _money(value: Decimal) -> Decimal:
    return value.quantize(MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def _qty(value: Decimal) -> Decimal:
    return value.quantize(QUANTITY_QUANTUM, rounding=ROUND_HALF_UP)


def _ser(value: Any) -> str | None:
    if value is None:
        return None
    return format(Decimal(value), "f")


def _dec(value: Any, label: str, *, allow_zero: bool = False) -> Decimal:
    if value is None or str(value).strip() == "":
        raise MaquilaError(f"El campo '{label}' es obligatorio.")

    try:
        result = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise MaquilaError(f"El campo '{label}' debe ser numérico.") from exc

    if not result.is_finite():
        raise MaquilaError(f"El campo '{label}' debe ser un número finito.")

    if result < ZERO or (result == ZERO and not allow_zero):
        expected = "mayor o igual a cero" if allow_zero else "mayor que cero"
        raise MaquilaError(f"El campo '{label}' debe ser {expected}.")

    return result


def _required(session: Session, model: type, record_id: int | None, label: str):
    record = session.get(model, record_id) if record_id is not None else None

    if record is None:
        raise MaquilaError(f"No existe {label}.")

    if hasattr(record, "is_active") and not record.is_active:
        raise MaquilaError(f"{label.capitalize()} está inactivo.")

    return record


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _days_between(start: datetime | None, end: datetime | None) -> int | None:
    start = _aware(start)
    end = _aware(end) or datetime.now(timezone.utc)

    if start is None:
        return None

    return max((end - start).days, 0)


# ---------------------------------------------------------------------------
# Fase 1 · Entrega
# ---------------------------------------------------------------------------


def start_maquila_delivery(
    session: Session,
    request: MaquilaDeliveryRequest,
    *,
    created_by_id: int | None = None,
) -> dict[str, Any]:
    """Registra la entrega del pergamino y lo descuenta del inventario."""

    order_number = (request.order_number or "").strip()

    if not order_number:
        raise MaquilaError("Debes ingresar un número de orden.")

    if not request.sources:
        raise MaquilaError("Debes registrar al menos un lote de pergamino.")

    if request.delivered_at is None:
        raise MaquilaError("Debes indicar la fecha de entrega.")

    duplicate = session.scalar(
        select(ProductionOrder.id).where(
            ProductionOrder.order_number == order_number
        )
    )

    if duplicate is not None:
        raise MaquilaError(f"La orden '{order_number}' ya existe.")

    _required(session, ProductionProcess, request.process_id, "el proceso")
    executor = _required(
        session, Party, request.executor_party_id, "el maquilador"
    )

    if request.processor_location_id is not None:
        _required(
            session,
            InventoryLocation,
            request.processor_location_id,
            "la ubicación del maquilador",
        )

    preview_request = ProductionPreviewRequest(
        mode="REAL",
        order_number=order_number,
        source_product_id=None,
        source_batch_id=None,
        source_location_id=None,
        source_quantity=ZERO,
        source_unit_id=None,
        source_quantity_base=ZERO,
        sources=tuple(request.sources),
        currency=request.currency or "COP",
    )

    try:
        source_rows = _resolve_production_sources(
            session, preview_request, lock_balances=True
        )
    except ProductionPreviewValidationError as exc:
        raise MaquilaError(str(exc)) from exc

    total_kg = sum((row["quantity_base"] for row in source_rows), ZERO)
    total_cost = _money(sum((row["line_cost"] for row in source_rows), ZERO))
    delivered_at = request.delivered_at
    note_parts = [
        f"Remisión: {request.document_number.strip()}"
        if request.document_number and request.document_number.strip()
        else None,
        request.notes.strip() if request.notes and request.notes.strip() else None,
    ]
    notes = " | ".join(part for part in note_parts if part) or None

    order = ProductionOrder(
        order_number=order_number,
        status="IN_PROGRESS",
        planned_start_date=delivered_at.date(),
        started_at=delivered_at,
        total_input_cost=total_cost,
        total_process_cost=ZERO,
        total_overhead_cost=ZERO,
        total_cost=total_cost,
        output_quantity_base=ZERO,
        waste_quantity_base=ZERO,
        currency=request.currency or "COP",
        notes=notes,
        created_by_id=created_by_id,
        updated_by_id=created_by_id,
    )
    session.add(order)
    session.flush()

    execution = ProcessExecution(
        production_order_id=order.id,
        process_id=request.process_id,
        sequence_no=1,
        executor_type="EXTERNAL",
        executor_party_id=executor.id,
        location_id=request.processor_location_id,
        status="SENT",
        sent_at=delivered_at,
        started_at=delivered_at,
        input_quantity_base=total_kg,
        output_quantity_base=ZERO,
        waste_quantity_base=ZERO,
        computed_cost=ZERO,
        currency=request.currency or "COP",
        notes=notes,
        created_by_id=created_by_id,
        updated_by_id=created_by_id,
    )
    session.add(execution)
    session.flush()

    movement_ids: list[int] = []

    for row in source_rows:
        batch = row["batch"]
        humidity = request.humidity_by_batch.get(batch.id)

        if humidity is not None:
            value = _dec(humidity, "humedad %", allow_zero=True)

            if value > HUNDRED:
                raise MaquilaError("La humedad no puede superar 100 %.")

            batch.humidity_pct = _money(value)

        production_input = ProductionInput(
            production_order_id=order.id,
            process_execution_id=execution.id,
            product_id=row["product"].id,
            batch_id=batch.id,
            quantity=row["quantity"],
            unit_id=row["unit_id"],
            quantity_base=row["quantity_base"],
            unit_cost=row["unit_cost"],
            total_cost=row["line_cost"],
            currency=request.currency or "COP",
            consumed_at=delivered_at,
            notes=row["notes"] or "Pergamino entregado a maquila.",
        )
        session.add(production_input)
        session.flush()

        try:
            movement = create_production_input_movement(
                session,
                product_id=row["product"].id,
                location_id=row["location"].id,
                quantity=row["quantity"],
                unit_id=row["unit_id"],
                quantity_base=row["quantity_base"],
                batch_id=batch.id,
                reference_id=production_input.id,
                occurred_at=delivered_at,
                created_by_id=created_by_id,
                notes=production_input.notes,
            )
        except InventoryError as exc:
            raise MaquilaError(str(exc)) from exc

        production_input.movement_id = movement.id
        movement_ids.append(movement.id)

    session.flush()

    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "execution_id": execution.id,
        "executor_name": getattr(executor, "display_name", None),
        "delivered_at": delivered_at.isoformat(),
        "source_count": len(source_rows),
        "delivered_kg": _ser(_qty(total_kg)),
        "coffee_value": _ser(total_cost),
        "movement_ids": movement_ids,
    }


# ---------------------------------------------------------------------------
# Fase 2 · Recolección
# ---------------------------------------------------------------------------


def _load_pending_order(
    session: Session, order_id: int, *, lock: bool
) -> tuple[ProductionOrder, ProcessExecution, list[dict[str, Any]]]:
    statement = select(ProductionOrder).where(ProductionOrder.id == order_id)

    if lock:
        statement = statement.with_for_update()

    order = session.scalar(statement)

    if order is None:
        raise MaquilaError("La orden no existe.")

    if order.status != "IN_PROGRESS":
        raise MaquilaError(
            f"La orden {order.order_number} no está en maquila "
            f"(estado {order.status})."
        )

    execution = session.scalar(
        select(ProcessExecution).where(
            ProcessExecution.production_order_id == order.id,
            ProcessExecution.sequence_no == 1,
        )
    )

    if execution is None or execution.status not in ("SENT", "IN_PROGRESS"):
        raise MaquilaError(
            f"La orden {order.order_number} no tiene café pendiente de recoger."
        )

    inputs = session.scalars(
        select(ProductionInput)
        .where(
            ProductionInput.production_order_id == order.id,
            ProductionInput.process_execution_id == execution.id,
        )
        .order_by(ProductionInput.id)
    ).all()

    if not inputs:
        raise MaquilaError("La orden no tiene pergamino entregado.")

    sources: list[dict[str, Any]] = []

    for item in inputs:
        sources.append(
            {
                "input": item,
                "product": session.get(Product, item.product_id),
                "batch": session.get(Batch, item.batch_id),
                "quantity": Decimal(item.quantity),
                "quantity_base": Decimal(item.quantity_base),
                "unit_id": item.unit_id,
                "unit_cost": Decimal(item.unit_cost),
                "line_cost": Decimal(item.total_cost),
            }
        )

    return order, execution, sources


def _build_pickup_plan(
    session: Session,
    order_id: int,
    request: MaquilaPickupRequest,
    *,
    lock: bool,
) -> dict[str, Any]:
    order, execution, sources = _load_pending_order(session, order_id, lock=lock)

    if request.picked_up_at is None:
        raise MaquilaError("Debes indicar la fecha de recolección.")

    delivered_at = _aware(execution.sent_at)
    picked_at = _aware(request.picked_up_at)

    if delivered_at and picked_at < delivered_at:
        raise MaquilaError(
            "La recolección no puede ser anterior a la fecha de entrega."
        )

    destination = _required(
        session,
        InventoryLocation,
        request.destination_location_id,
        "la ubicación destino",
    )

    if not request.outputs:
        raise MaquilaError("Debes registrar al menos un producto empacado.")

    source_batch_ids = {row["batch"].id for row in sources}
    unit_kg = sources[0]["unit_id"]
    outputs: list[dict[str, Any]] = []
    seen_codes: set[str] = set()

    for item in request.outputs:
        product = _required(session, Product, item.product_id, "un producto empacado")

        try:
            _validate_output_product(product)
        except ProductionPreviewValidationError as exc:
            raise MaquilaError(str(exc)) from exc

        if item.output_kind not in OUTPUT_KINDS:
            raise MaquilaError(f"Tipo de salida inválido: {item.output_kind}.")

        code = (item.batch_code or "").strip()

        if not code:
            raise MaquilaError(f"'{product.name}' necesita código de lote.")

        if code in seen_codes:
            raise MaquilaError(f"El código de lote '{code}' está repetido.")

        seen_codes.add(code)

        if session.scalar(select(Batch.id).where(Batch.batch_code == code)):
            raise MaquilaError(f"El código de lote '{code}' ya existe.")

        for batch_id in item.source_batch_ids:
            if batch_id not in source_batch_ids:
                raise MaquilaError(
                    f"'{product.name}' apunta a un lote que no pertenece a la orden."
                )

        outputs.append(
            {
                "product": product,
                "quantity": _qty(_dec(item.quantity, f"cantidad de '{product.name}'")),
                "weight": _qty(
                    _dec(item.net_weight_kg, f"peso neto de '{product.name}'")
                ),
                "unit_id": product.base_unit_id,
                "batch_code": code,
                "source_keys": tuple(item.source_batch_ids) or None,
                "output_kind": item.output_kind,
                "notes": item.notes,
            }
        )

    explicit_wastes: list[dict[str, Any]] = []

    for item in request.wastes:
        if item.waste_type not in WASTE_TYPES:
            raise MaquilaError(f"Tipo de merma inválido: {item.waste_type}.")

        if item.source_batch_id is not None and item.source_batch_id not in source_batch_ids:
            raise MaquilaError("Una merma apunta a un lote que no es de la orden.")

        explicit_wastes.append(
            {
                "waste_type": item.waste_type,
                "kg": _qty(_dec(item.quantity_kg, "kilos de merma")),
                "source_key": item.source_batch_id,
                "notes": item.notes,
            }
        )

    supplies: list[dict[str, Any]] = []

    for item in request.supplies:
        product = _required(session, Product, item.product_id, "un empaque o insumo")
        location = _required(
            session, InventoryLocation, item.location_id, "la ubicación de un insumo"
        )

        if product.tracks_batches and item.batch_id is None:
            raise MaquilaError(f"'{product.name}' exige un lote.")

        quantity = _qty(_dec(item.quantity, f"cantidad de '{product.name}'"))
        available = get_available_quantity(
            session, product.id, location.id, item.batch_id
        )

        if quantity > available:
            raise MaquilaError(
                f"No hay suficiente inventario de '{product.name}' "
                f"en '{location.name}' (disponible {available})."
            )

        average = session.scalar(
            select(InventoryBalance.average_unit_cost).where(
                InventoryBalance.product_id == product.id,
                InventoryBalance.location_id == location.id,
                InventoryBalance.batch_id == item.batch_id
                if item.batch_id is not None
                else InventoryBalance.batch_id.is_(None),
            )
        )
        unit_cost = Decimal(str(average or ZERO))

        supplies.append(
            {
                "product": product,
                "location": location,
                "batch_id": item.batch_id,
                "quantity": quantity,
                "unit_id": product.base_unit_id,
                "unit_cost": unit_cost,
                "line_cost": _money(quantity * unit_cost),
                "notes": item.notes,
            }
        )

    manual_costs: list[dict[str, Any]] = []
    process_cost = ZERO
    overhead_cost = ZERO

    for item in request.manual_costs:
        if item.cost_type not in PRODUCTION_COST_TYPES:
            raise MaquilaError(f"Tipo de costo inválido: {item.cost_type}.")

        if not item.description or not item.description.strip():
            raise MaquilaError("Todo costo manual necesita una descripción.")

        amount = _money(_dec(item.amount, item.description))

        if item.supplier_party_id is not None:
            _required(session, Party, item.supplier_party_id, "el proveedor del costo")

        is_executor_cost = (
            item.cost_type == "OTHER"
            and item.supplier_party_id is not None
            and item.supplier_party_id == execution.executor_party_id
        )

        if is_executor_cost:
            process_cost += amount
        else:
            overhead_cost += amount

        manual_costs.append(
            {
                "cost_type": item.cost_type,
                "description": item.description.strip(),
                "amount": amount,
                "supplier_party_id": item.supplier_party_id,
                "supplier_document_number": item.supplier_document_number,
                "occurred_on": item.occurred_on,
                "notes": item.notes,
                "is_executor_cost": is_executor_cost,
            }
        )

    supplies_cost = _money(sum((row["line_cost"] for row in supplies), ZERO))
    shared_cost = _money(supplies_cost + process_cost + overhead_cost)

    try:
        allocation = allocate_pickup(
            [
                {
                    "key": row["batch"].id,
                    "kg": row["quantity_base"],
                    "cost": row["line_cost"],
                }
                for row in sources
            ],
            [
                {"weight": row["weight"], "source_keys": row["source_keys"]}
                for row in outputs
            ],
            explicit_wastes,
            shared_cost,
            auto_classify_residual=request.auto_classify_residual,
        )
    except AllocationError as exc:
        raise MaquilaError(str(exc)) from exc

    coffee_cost = _money(sum((row["line_cost"] for row in sources), ZERO))
    total_cost = _money(coffee_cost + shared_cost)
    source_kg = sum((row["quantity_base"] for row in sources), ZERO)
    output_kg = sum((row["weight"] for row in outputs), ZERO)
    waste_kg = sum((item["kg"] for item in allocation["wastes"]), ZERO)
    units = sum((row["quantity"] for row in outputs), ZERO)

    for index, row in enumerate(outputs):
        cost = allocation["total_cost"][index]
        row["allocated_cost"] = cost
        row["unit_cost"] = _money(cost / row["quantity"])
        row["cost_allocation_pct"] = (
            (cost / total_cost).quantize(PERCENT_QUANTUM, rounding=ROUND_HALF_UP)
            if total_cost > ZERO
            else ZERO
        )

    warnings: list[str] = []

    if process_cost <= ZERO:
        warnings.append(
            "Falta registrar el costo de maquila de esta orden. "
            "El costo por unidad quedará sin ese valor."
        )

    if any(row["source_keys"] is None for row in outputs) and len(sources) > 1:
        warnings.append(
            "Hay productos sin lote de origen asignado: su costo de café "
            "se calcula como mezcla de todos los lotes."
        )

    if any(item["auto"] for item in allocation["wastes"]):
        warnings.append(
            "La diferencia de kilos se registró como merma de proceso."
        )

    return {
        "order": order,
        "execution": execution,
        "sources": sources,
        "outputs": outputs,
        "supplies": supplies,
        "manual_costs": manual_costs,
        "allocation": allocation,
        "destination": destination,
        "unit_kg": unit_kg,
        "picked_at": request.picked_up_at,
        "totals": {
            "source_kg": source_kg,
            "output_kg": output_kg,
            "waste_kg": waste_kg,
            "units": units,
            "coffee_cost": coffee_cost,
            "supplies_cost": supplies_cost,
            "process_cost": process_cost,
            "overhead_cost": overhead_cost,
            "total_input_cost": _money(coffee_cost + supplies_cost),
            "total_cost": total_cost,
            "yield_pct": (output_kg / source_kg) if source_kg > ZERO else ZERO,
        },
        "warnings": warnings,
    }


def _serialize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    totals = plan["totals"]
    allocation = plan["allocation"]
    execution = plan["execution"]
    sources = plan["sources"]

    per_source = []

    for index, item in enumerate(allocation["per_source"]):
        batch = sources[index]["batch"]
        per_source.append(
            {
                "batch_id": batch.id,
                "batch_code": batch.batch_code,
                "product_name": sources[index]["product"].name,
                "kg_in": _ser(_qty(item["kg_in"])),
                "kg_packed": _ser(_qty(item["kg_packed"])),
                "kg_waste": _ser(_qty(item["kg_waste"])),
                "yield_display_pct": _ser(
                    (item["yield_pct"] * HUNDRED).quantize(Decimal("0.01"))
                ),
                "coffee_cost": _ser(item["coffee_cost"]),
            }
        )

    return {
        "valid": True,
        "order_id": plan["order"].id,
        "order_number": plan["order"].order_number,
        "delivered_at": execution.sent_at.isoformat() if execution.sent_at else None,
        "days_in_maquila": _days_between(execution.sent_at, plan["picked_at"]),
        "destination_location_id": plan["destination"].id,
        "destination_location_name": plan["destination"].name,
        "summary": {
            "source_kg": _ser(_qty(totals["source_kg"])),
            "output_kg": _ser(_qty(totals["output_kg"])),
            "waste_kg": _ser(_qty(totals["waste_kg"])),
            "units": _ser(_qty(totals["units"])),
            "yield_pct": _ser(totals["yield_pct"].quantize(PERCENT_QUANTUM)),
            "yield_display_pct": _ser(
                (totals["yield_pct"] * HUNDRED).quantize(Decimal("0.01"))
            ),
            "coffee_cost": _ser(totals["coffee_cost"]),
            "supplies_cost": _ser(totals["supplies_cost"]),
            "process_cost": _ser(totals["process_cost"]),
            "overhead_cost": _ser(totals["overhead_cost"]),
            "total_cost": _ser(totals["total_cost"]),
        },
        "per_source": per_source,
        "outputs": [
            {
                "product_id": row["product"].id,
                "product_name": row["product"].name,
                "batch_code": row["batch_code"],
                "quantity": _ser(row["quantity"]),
                "net_weight_kg": _ser(row["weight"]),
                "allocated_cost": _ser(row["allocated_cost"]),
                "unit_cost": _ser(row["unit_cost"]),
                "cost_allocation_pct": _ser(row["cost_allocation_pct"]),
            }
            for row in plan["outputs"]
        ],
        "wastes": [
            {
                "waste_type": item["waste_type"],
                "kg": _ser(item["kg"]),
                "batch_code": sources[item["source_index"]]["batch"].batch_code,
                "auto": item["auto"],
            }
            for item in allocation["wastes"]
        ],
        "supplies": [
            {
                "product_name": row["product"].name,
                "location_name": row["location"].name,
                "quantity": _ser(row["quantity"]),
                "line_cost": _ser(row["line_cost"]),
            }
            for row in plan["supplies"]
        ],
        "manual_costs": [
            {
                "cost_type": row["cost_type"],
                "description": row["description"],
                "amount": _ser(row["amount"]),
                "is_executor_cost": row["is_executor_cost"],
            }
            for row in plan["manual_costs"]
        ],
        "warnings": plan["warnings"],
    }


def preview_maquila_pickup(
    session: Session,
    order_id: int,
    request: MaquilaPickupRequest,
) -> dict[str, Any]:
    """Calcula la recolección sin escribir nada (solo lectura)."""

    return _serialize_plan(
        _build_pickup_plan(session, order_id, request, lock=False)
    )


def complete_maquila_pickup(
    session: Session,
    order_id: int,
    request: MaquilaPickupRequest,
    *,
    created_by_id: int | None = None,
) -> dict[str, Any]:
    """Completa la recolección: lotes hijos, inventario, mermas, costos y rendimiento."""

    plan = _build_pickup_plan(session, order_id, request, lock=True)
    order: ProductionOrder = plan["order"]
    execution: ProcessExecution = plan["execution"]
    sources = plan["sources"]
    outputs = plan["outputs"]
    allocation = plan["allocation"]
    destination: InventoryLocation = plan["destination"]
    totals = plan["totals"]
    occurred_at = plan["picked_at"]
    produced_on = occurred_at.date()
    currency = order.currency or "COP"

    # -- Mermas ------------------------------------------------------------
    waste_records = []

    for item in allocation["wastes"]:
        source = sources[item["source_index"]]
        record = ProductionWaste(
            production_order_id=order.id,
            process_execution_id=execution.id,
            product_id=source["product"].id,
            batch_id=source["batch"].id,
            quantity=item["kg"],
            unit_id=plan["unit_kg"],
            quantity_base=item["kg"],
            waste_type=item["waste_type"],
            is_expected=True,
            is_recoverable=False,
            recovered_product_id=None,
            cost_treatment="ABSORBED_BY_OUTPUT",
            cost_amount=ZERO,
            occurred_at=occurred_at,
            notes=item.get("notes"),
        )
        session.add(record)
        waste_records.append(record)

    # -- Empaques e insumos --------------------------------------------------
    for row in plan["supplies"]:
        supply = ProductionInput(
            production_order_id=order.id,
            process_execution_id=None,
            product_id=row["product"].id,
            batch_id=row["batch_id"],
            quantity=row["quantity"],
            unit_id=row["unit_id"],
            quantity_base=row["quantity"],
            unit_cost=row["unit_cost"],
            total_cost=row["line_cost"],
            currency=currency,
            consumed_at=occurred_at,
            notes=row["notes"],
        )
        session.add(supply)
        session.flush()

        try:
            movement = create_production_input_movement(
                session,
                product_id=row["product"].id,
                location_id=row["location"].id,
                quantity=row["quantity"],
                unit_id=row["unit_id"],
                quantity_base=row["quantity"],
                batch_id=row["batch_id"],
                reference_id=supply.id,
                occurred_at=occurred_at,
                created_by_id=created_by_id,
                notes=row["notes"],
            )
        except InventoryError as exc:
            raise MaquilaError(str(exc)) from exc

        supply.movement_id = movement.id

    # -- Costos manuales -----------------------------------------------------
    for row in plan["manual_costs"]:
        session.add(
            ProductionCost(
                production_order_id=order.id,
                process_execution_id=execution.id if row["is_executor_cost"] else None,
                cost_type=row["cost_type"],
                description=row["description"],
                amount=row["amount"],
                currency=currency,
                supplier_party_id=row["supplier_party_id"],
                supplier_document_number=row["supplier_document_number"],
                occurred_on=row["occurred_on"] or produced_on,
                notes=row["notes"],
            )
        )

    session.flush()

    # -- Lotes hijos, salidas, inventario y linaje --------------------------
    lineage_by_output: dict[int, list[dict[str, Any]]] = {}

    for item in allocation["lineage"]:
        lineage_by_output.setdefault(item["output_index"], []).append(item)

    created_outputs = []

    for index, row in enumerate(outputs):
        origin = _common_batch_origin(
            [
                sources[source_index]
                for source_index in allocation["source_indexes"][index]
            ]
        )

        batch = Batch(
            batch_code=row["batch_code"],
            product_id=row["product"].id,
            batch_type="PRODUCED",
            origin_party_id=origin["origin_party_id"],
            origin_address_id=origin["origin_address_id"],
            farm_name=origin["farm_name"],
            municipality_name=origin["municipality_name"],
            harvest_year=origin["harvest_year"],
            harvest_period=origin["harvest_period"],
            production_order_id=order.id,
            initial_quantity=row["quantity"],
            unit_id=row["unit_id"],
            unit_cost=row["unit_cost"],
            currency=currency,
            received_date=produced_on,
            production_date=produced_on,
            status="ACTIVE",
            quality_notes=row["notes"],
            created_by_id=created_by_id,
            updated_by_id=created_by_id,
        )
        session.add(batch)
        session.flush()

        output = ProductionOutput(
            production_order_id=order.id,
            process_execution_id=execution.id,
            product_id=row["product"].id,
            batch_id=batch.id,
            quantity=row["quantity"],
            unit_id=row["unit_id"],
            quantity_base=row["quantity"],
            output_kind=row["output_kind"],
            cost_allocation_pct=row["cost_allocation_pct"],
            allocated_cost=row["allocated_cost"],
            unit_cost=row["unit_cost"],
            currency=currency,
            location_id=destination.id,
            produced_at=occurred_at,
            notes=row["notes"],
        )
        session.add(output)
        session.flush()

        try:
            movement = create_production_output_movement(
                session,
                product_id=row["product"].id,
                location_id=destination.id,
                quantity=row["quantity"],
                unit_id=row["unit_id"],
                quantity_base=row["quantity"],
                batch_id=batch.id,
                unit_cost=row["unit_cost"],
                total_cost=row["allocated_cost"],
                reference_id=output.id,
                occurred_at=occurred_at,
                created_by_id=created_by_id,
                notes=row["notes"],
            )
        except InventoryError as exc:
            raise MaquilaError(str(exc)) from exc

        output.movement_id = movement.id

        for link in lineage_by_output.get(index, []):
            session.add(
                BatchLineage(
                    child_batch_id=batch.id,
                    parent_batch_id=sources[link["source_index"]]["batch"].id,
                    quantity_consumed=link["kg_consumed"],
                    unit_id=sources[link["source_index"]]["unit_id"],
                    contribution_pct=link["contribution_pct"],
                    production_order_id=order.id,
                )
            )

        created_outputs.append((output, batch, movement))

    # -- Ejecución y orden ---------------------------------------------------
    yield_pct = totals["yield_pct"].quantize(PERCENT_QUANTUM, rounding=ROUND_HALF_UP)
    process_cost = totals["process_cost"]

    execution.status = "RECEIVED"
    execution.finished_at = occurred_at
    execution.received_at = occurred_at
    execution.output_quantity_base = totals["output_kg"]
    execution.waste_quantity_base = totals["waste_kg"]
    execution.yield_pct = yield_pct
    execution.computed_cost = process_cost
    execution.actual_cost = process_cost if process_cost > ZERO else None
    execution.updated_by_id = created_by_id

    order.status = "COMPLETED"
    order.completed_at = occurred_at
    order.total_input_cost = totals["total_input_cost"]
    order.total_process_cost = process_cost
    order.total_overhead_cost = totals["overhead_cost"]
    order.total_cost = totals["total_cost"]
    order.output_quantity_base = totals["output_kg"]
    order.waste_quantity_base = totals["waste_kg"]
    order.yield_pct = yield_pct
    order.unit_cost = _money(totals["total_cost"] / totals["units"])
    order.planned_quantity = totals["units"]
    order.updated_by_id = created_by_id
    session.flush()

    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "total_cost": _ser(totals["total_cost"]),
        "yield_display_pct": _ser(
            (totals["yield_pct"] * HUNDRED).quantize(Decimal("0.01"))
        ),
        "destination_location_name": destination.name,
        "waste_count": len(waste_records),
        "outputs": [
            {
                "production_output_id": output.id,
                "batch_id": batch.id,
                "batch_code": batch.batch_code,
                "quantity": _ser(output.quantity),
                "unit_cost": _ser(output.unit_cost),
                "allocated_cost": _ser(output.allocated_cost),
                "movement_id": movement.id,
            }
            for output, batch, movement in created_outputs
        ],
    }


# ---------------------------------------------------------------------------
# Consultas para pantallas e informes
# ---------------------------------------------------------------------------


def list_orders_in_maquila(session: Session) -> list[dict[str, Any]]:
    """Órdenes con café en poder del maquilador, de la más antigua a la más nueva."""

    rows = session.execute(
        select(ProductionOrder, ProcessExecution)
        .select_from(ProductionOrder)
        .join(
            ProcessExecution,
            ProcessExecution.production_order_id == ProductionOrder.id,
        )
        .where(
            ProductionOrder.status == "IN_PROGRESS",
            ProcessExecution.status.in_(("SENT", "IN_PROGRESS")),
        )
        .order_by(ProcessExecution.sent_at, ProductionOrder.id)
    ).all()

    result = []

    for order, execution in rows:
        inputs = session.scalars(
            select(ProductionInput).where(
                ProductionInput.production_order_id == order.id,
                ProductionInput.process_execution_id == execution.id,
            )
        ).all()
        executor = (
            session.get(Party, execution.executor_party_id)
            if execution.executor_party_id
            else None
        )

        result.append(
            {
                "order_id": order.id,
                "order_number": order.order_number,
                "executor_name": getattr(executor, "display_name", None),
                "delivered_at": execution.sent_at,
                "days_in_maquila": _days_between(execution.sent_at, None),
                "delivered_kg": sum((Decimal(i.quantity_base) for i in inputs), ZERO),
                "coffee_value": Decimal(order.total_input_cost),
                "sources": [
                    {
                        "batch_id": item.batch_id,
                        "batch_code": (
                            session.get(Batch, item.batch_id).batch_code
                            if item.batch_id
                            else None
                        ),
                        "product_name": session.get(Product, item.product_id).name,
                        "kg": Decimal(item.quantity_base),
                    }
                    for item in inputs
                ],
            }
        )

    return result


def get_maquila_timeline(session: Session, order_id: int) -> dict[str, Any]:
    """Cómo se hizo la corrida: entrega, recolección, kilos, mermas y costos.

    Sirve también para órdenes históricas (una sola ejecución integral).
    """

    order = session.get(ProductionOrder, order_id)

    if order is None:
        raise MaquilaError("La orden no existe.")

    executions = session.scalars(
        select(ProcessExecution)
        .where(ProcessExecution.production_order_id == order.id)
        .order_by(ProcessExecution.sequence_no)
    ).all()

    phases = []

    for execution in executions:
        executor = (
            session.get(Party, execution.executor_party_id)
            if execution.executor_party_id
            else None
        )
        process = session.get(ProductionProcess, execution.process_id)
        inputs = session.scalars(
            select(ProductionInput).where(
                ProductionInput.process_execution_id == execution.id
            )
        ).all()

        phases.append(
            {
                "execution_id": execution.id,
                "sequence_no": execution.sequence_no,
                "process_name": process.name if process else None,
                "executor_name": getattr(executor, "display_name", None),
                "status": execution.status,
                "delivered_at": execution.sent_at or execution.started_at,
                "picked_up_at": execution.received_at or execution.finished_at,
                "days_in_maquila": _days_between(
                    execution.sent_at or execution.started_at,
                    execution.received_at or execution.finished_at,
                ),
                "input_kg": Decimal(execution.input_quantity_base),
                "output_kg": Decimal(execution.output_quantity_base),
                "waste_kg": Decimal(execution.waste_quantity_base),
                "yield_pct": execution.yield_pct,
                "computed_cost": Decimal(execution.computed_cost),
                "actual_cost": execution.actual_cost,
                "sources": [
                    {
                        "batch_code": (
                            session.get(Batch, item.batch_id).batch_code
                            if item.batch_id
                            else None
                        ),
                        "product_name": session.get(Product, item.product_id).name,
                        "kg": Decimal(item.quantity_base),
                        "cost": Decimal(item.total_cost),
                    }
                    for item in inputs
                ],
            }
        )

    outputs = session.scalars(
        select(ProductionOutput).where(
            ProductionOutput.production_order_id == order.id
        )
    ).all()
    wastes = session.scalars(
        select(ProductionWaste).where(ProductionWaste.production_order_id == order.id)
    ).all()
    costs = session.scalars(
        select(ProductionCost).where(ProductionCost.production_order_id == order.id)
    ).all()

    return {
        "order_id": order.id,
        "order_number": order.order_number,
        "status": order.status,
        "phases": phases,
        "totals": {
            "input_cost": Decimal(order.total_input_cost),
            "process_cost": Decimal(order.total_process_cost),
            "overhead_cost": Decimal(order.total_overhead_cost),
            "total_cost": Decimal(order.total_cost),
            "output_kg": Decimal(order.output_quantity_base),
            "waste_kg": Decimal(order.waste_quantity_base),
            "yield_pct": order.yield_pct,
            "unit_cost": order.unit_cost,
        },
        "outputs": [
            {
                "batch_code": session.get(Batch, item.batch_id).batch_code
                if item.batch_id
                else None,
                "product_name": session.get(Product, item.product_id).name,
                "quantity": Decimal(item.quantity),
                "unit_cost": item.unit_cost,
                "allocated_cost": Decimal(item.allocated_cost),
            }
            for item in outputs
        ],
        "wastes": [
            {
                "waste_type": item.waste_type,
                "kg": Decimal(item.quantity_base),
                "batch_code": session.get(Batch, item.batch_id).batch_code
                if item.batch_id
                else None,
            }
            for item in wastes
        ],
        "costs": [
            {
                "cost_type": item.cost_type,
                "description": item.description,
                "amount": Decimal(item.amount),
            }
            for item in costs
        ],
    }


__all__ = [
    "MaquilaCostRequest",
    "MaquilaDeliveryRequest",
    "MaquilaError",
    "MaquilaOutputRequest",
    "MaquilaPickupRequest",
    "MaquilaSupplyRequest",
    "MaquilaWasteRequest",
    "complete_maquila_pickup",
    "get_maquila_timeline",
    "list_orders_in_maquila",
    "preview_maquila_pickup",
    "start_maquila_delivery",
]
