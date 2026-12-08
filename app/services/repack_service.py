"""Reempaque: una bolsa grande de café terminado se convierte en bolsas pequeñas.

Reglas de negocio (ver app/maquila/repack_domain.py):
- Un solo lote origen por operación: la variedad nunca se mezcla.
- Los productos de salida se buscan por variedad + proceso + molienda + gramaje.
  Si falta alguno, la presentación se marca como "falta crear" y no se puede usar.
- El sobrante pasa a muestras de 30 g y lo que no alcanza queda como merma.
- El costo de la bolsa grande y de los insumos lo absorben las unidades nuevas.

Las funciones no hacen commit ni rollback: la ruta controla la transacción.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.maquila.repack_domain import (
    RETAIL_SIZES,
    SAMPLE_GRAMS,
    RepackError,
    allocate_cost,
    plan_repack,
)
from app.models.batch import Batch, BatchLineage
from app.models.inventory import InventoryBalance, InventoryLocation
from app.models.product import CoffeeProfile, Product
from app.models.production import (
    ProcessExecution,
    ProductionInput,
    ProductionOrder,
    ProductionOutput,
    ProductionProcess,
)
from app.services.costing import CostingError, resolve_outbound_cost
from app.services.inventory_service import (
    InventoryError,
    create_production_input_movement,
    create_production_output_movement,
    get_available_quantity,
)

PROCESS_CODE = "EMPAQUE"
QTY = Decimal("0.0001")
MONEY = Decimal("0.01")
THOUSAND = Decimal("1000")


@dataclass(frozen=True)
class RepackSupply:
    product_id: int
    batch_id: int | None
    location_id: int
    quantity: Decimal


@dataclass(frozen=True)
class RepackRequest:
    batch_id: int
    location_id: int
    bags: int
    counts: dict[int, int]
    picked_at: datetime
    supplies: tuple[RepackSupply, ...] = ()
    notes: str | None = None


# ---------------------------------------------------------------------------
# Catálogo: qué se puede reempacar y qué falta crear
# ---------------------------------------------------------------------------


def _profile_gaps(product: Product, profile: CoffeeProfile | None) -> list[str]:
    gaps = []
    if profile is None:
        return ["perfil de café"]
    if not profile.variety:
        gaps.append("variedad")
    if not profile.process_method:
        gaps.append("proceso")
    if not profile.grind_type:
        gaps.append("molienda")
    if not profile.packaging_grams:
        gaps.append("gramaje")
    return gaps


def _find_products(session: Session, source: CoffeeProfile, grams: int, *, kind="FINISHED"):
    grind = (
        CoffeeProfile.grind_type.is_(None)
        if source.grind_type is None
        else CoffeeProfile.grind_type == source.grind_type
    )
    return session.scalars(
        select(Product)
        .join(CoffeeProfile, CoffeeProfile.product_id == Product.id)
        .where(
            Product.is_active.is_(True),
            Product.product_kind == kind,
            CoffeeProfile.variety == source.variety,
            CoffeeProfile.process_method == source.process_method,
            grind,
            CoffeeProfile.packaging_grams == Decimal(grams),
        )
        .order_by(Product.id)
    ).all()


def _label(profile: CoffeeProfile) -> str:
    return f"{profile.variety.title()} {profile.process_method.lower()}"


def _option(session: Session, source: CoffeeProfile, grams: int, *, is_sample=False) -> dict[str, Any]:
    found = _find_products(session, source, grams)
    what = f"muestra de {grams} g" if is_sample else f"producto de {grams} g"
    if not found:
        return {
            "grams": grams, "status": "missing", "product": None,
            "message": (
                f"Falta crear el {what} de {_label(source)}. Créalo en Origen y compras → "
                "Preparar catálogos y completa su perfil (variedad, proceso, molienda y gramaje) "
                "en el Catálogo."
            ),
        }
    if len(found) > 1:
        skus = ", ".join(p.sku for p in found)
        return {
            "grams": grams, "status": "ambiguous", "product": None,
            "message": f"Hay más de un {what} de {_label(source)} ({skus}). Deja uno solo activo en el Catálogo.",
        }
    return {"grams": grams, "status": "ok", "product": found[0], "message": ""}


def repack_sources(session: Session) -> list[dict[str, Any]]:
    """Lotes de café terminado con bolsas grandes disponibles en bodega."""
    rows = session.execute(
        select(
            Batch.id.label("batch_id"),
            Batch.batch_code.label("batch_code"),
            Product.name.label("product_name"),
            Product.sku.label("sku"),
            CoffeeProfile.packaging_grams.label("grams"),
            InventoryBalance.location_id.label("location_id"),
            InventoryLocation.name.label("location_name"),
            InventoryBalance.quantity_base.label("available"),
        )
        .join(Product, Product.id == Batch.product_id)
        .join(CoffeeProfile, CoffeeProfile.product_id == Product.id)
        .join(InventoryBalance, (InventoryBalance.batch_id == Batch.id)
              & (InventoryBalance.product_id == Product.id))
        .join(InventoryLocation, InventoryLocation.id == InventoryBalance.location_id)
        .where(
            Batch.status == "ACTIVE",
            Product.is_active.is_(True),
            Product.product_kind == "FINISHED",
            InventoryLocation.location_type == "WAREHOUSE",
            InventoryLocation.is_active.is_(True),
            InventoryBalance.quantity_base > 0,
            CoffeeProfile.packaging_grams > max(RETAIL_SIZES),
        )
        .order_by(Product.name, Batch.batch_code)
    ).mappings().all()
    return [dict(r) for r in rows]


def repack_catalog(session: Session, batch_id: int, location_id: int) -> dict[str, Any]:
    batch = session.get(Batch, batch_id)
    location = session.get(InventoryLocation, location_id)
    if batch is None or location is None:
        raise RepackError("El lote o la ubicación no existe.")
    product = session.get(Product, batch.product_id)
    profile = product.coffee_profile
    blockers: list[str] = []

    if product.product_kind != "FINISHED":
        blockers.append("Solo se reempaca café terminado.")
    gaps = _profile_gaps(product, profile)
    if gaps:
        blockers.append(
            f"'{product.name}' no tiene completo su perfil de café (falta {', '.join(gaps)}). "
            "Complétalo en el Catálogo."
        )

    sizes: list[dict[str, Any]] = []
    sample: dict[str, Any] | None = None
    if not gaps:
        source_grams = int(profile.packaging_grams)
        sizes = [_option(session, profile, g) for g in RETAIL_SIZES if g < source_grams]
        sample = _option(session, profile, SAMPLE_GRAMS, is_sample=True)
        if not any(s["status"] == "ok" for s in sizes):
            blockers.append("No hay ninguna presentación de destino creada para esta variedad.")
    available = get_available_quantity(session, product.id, location.id, batch.id)
    return {
        "batch": batch, "product": product, "profile": profile, "location": location,
        "available": available, "source_grams": int(profile.packaging_grams) if profile and profile.packaging_grams else 0,
        "sizes": sizes, "sample": sample, "blockers": blockers,
    }


# ---------------------------------------------------------------------------
# Plan (vista previa) y confirmación
# ---------------------------------------------------------------------------


def _unique_code(session: Session, base: str, taken: set[str]) -> str:
    code, n = base[:40], 1
    while code in taken or session.scalar(select(Batch.id).where(Batch.batch_code == code)):
        n += 1
        suffix = f"-{n}"
        code = base[: 40 - len(suffix)] + suffix
    taken.add(code)
    return code


def _build_plan(session: Session, req: RepackRequest) -> dict[str, Any]:
    cat = repack_catalog(session, req.batch_id, req.location_id)
    if cat["blockers"]:
        raise RepackError(cat["blockers"][0])
    batch, product, profile, location = cat["batch"], cat["product"], cat["profile"], cat["location"]
    if batch.status != "ACTIVE":
        raise RepackError("El lote origen no está activo.")

    by_grams = {s["grams"]: s for s in cat["sizes"]}
    available_sizes = tuple(g for g, s in by_grams.items() if s["status"] == "ok")
    sample = cat["sample"]
    plan = plan_repack(
        bags=req.bags, source_grams=cat["source_grams"], counts=dict(req.counts),
        available_sizes=available_sizes, sample_available=bool(sample and sample["status"] == "ok"),
    )
    if Decimal(req.bags) > cat["available"]:
        raise RepackError(f"Solo hay {cat['available']} bolsa(s) disponibles en '{location.name}'.")

    try:
        source_cost = resolve_outbound_cost(session, product.id, batch.id, location.id, Decimal(req.bags))
    except CostingError as exc:
        raise RepackError(str(exc)) from exc

    supplies = []
    for item in req.supplies:
        sp = session.get(Product, item.product_id)
        sl = session.get(InventoryLocation, item.location_id)
        if sp is None or sl is None or not sp.is_active:
            raise RepackError("Un insumo o su ubicación no existe o está inactivo.")
        if sp.tracks_batches and item.batch_id is None:
            raise RepackError(f"'{sp.name}' exige un lote.")
        if item.quantity <= 0:
            raise RepackError(f"La cantidad de '{sp.name}' debe ser mayor que cero.")
        if item.quantity > get_available_quantity(session, sp.id, sl.id, item.batch_id):
            raise RepackError(f"No hay suficiente '{sp.name}' en '{sl.name}'.")
        try:
            cost = resolve_outbound_cost(session, sp.id, item.batch_id, sl.id, item.quantity)
        except CostingError as exc:
            raise RepackError(str(exc)) from exc
        supplies.append({"product": sp, "location": sl, "batch_id": item.batch_id,
                         "quantity": item.quantity, "total_cost": Decimal(cost.total_cost)})

    supplies_cost = sum((s["total_cost"] for s in supplies), Decimal(0))
    total_cost = (Decimal(source_cost.total_cost) + supplies_cost).quantize(MONEY, rounding=ROUND_HALF_UP)

    taken: set[str] = set()
    outputs = []
    for grams, units in sorted(plan.counts.items()):
        outputs.append({"grams": grams, "units": units, "product": by_grams[grams]["product"],
                        "code": _unique_code(session, f"{batch.batch_code}-R{grams}", taken)})
    if plan.samples:
        outputs.append({"grams": SAMPLE_GRAMS, "units": plan.samples, "product": sample["product"],
                        "code": _unique_code(session, f"{batch.batch_code}-M{SAMPLE_GRAMS}", taken),
                        "is_sample": True})
    for row in outputs:
        if row["product"].base_unit_id != product.base_unit_id:
            raise RepackError(f"'{row['product'].name}' usa otra unidad base que el producto de origen.")

    costs = allocate_cost(total_cost, [(r["code"], r["grams"] * r["units"], r["units"]) for r in outputs])
    for row in outputs:
        row["grams_total"] = row["grams"] * row["units"]
        row["allocated_cost"] = costs[row["code"]]
        row["unit_cost"] = (row["allocated_cost"] / row["units"]).quantize(QTY, rounding=ROUND_HALF_UP)
        row["share"] = (Decimal(row["grams_total"]) / Decimal(plan.output_grams))

    return {"cat": cat, "plan": plan, "outputs": outputs, "supplies": supplies,
            "source_cost": Decimal(source_cost.total_cost), "supplies_cost": supplies_cost,
            "total_cost": total_cost, "request": req}


def _serialize(built: dict[str, Any]) -> dict[str, Any]:
    plan, cat = built["plan"], built["cat"]
    return {
        "source_name": cat["product"].name, "batch_code": cat["batch"].batch_code,
        "bags": plan.bags, "total_grams": plan.total_grams, "used_grams": plan.used_grams,
        "leftover_grams": plan.leftover_grams, "samples": plan.samples, "waste_grams": plan.waste_grams,
        "source_cost": built["source_cost"], "supplies_cost": built["supplies_cost"],
        "total_cost": built["total_cost"],
        "outputs": [{"name": r["product"].name, "code": r["code"], "units": r["units"],
                     "grams_total": r["grams_total"], "allocated_cost": r["allocated_cost"],
                     "unit_cost": r["unit_cost"], "is_sample": r.get("is_sample", False)}
                    for r in built["outputs"]],
        "supplies": [{"name": s["product"].name, "quantity": s["quantity"], "total_cost": s["total_cost"]}
                     for s in built["supplies"]],
    }


def preview_repack(session: Session, req: RepackRequest) -> dict[str, Any]:
    """Calcula el reempaque sin escribir nada."""
    return _serialize(_build_plan(session, req))


def complete_repack(session: Session, req: RepackRequest, *, created_by_id: int | None = None) -> dict[str, Any]:
    built = _build_plan(session, req)
    plan, cat = built["plan"], built["cat"]
    src_batch, src_product, location = cat["batch"], cat["product"], cat["location"]
    picked = req.picked_at if req.picked_at.tzinfo else req.picked_at.replace(tzinfo=timezone.utc)

    process = session.scalar(select(ProductionProcess).where(ProductionProcess.code == PROCESS_CODE))
    if process is None:
        raise RepackError(f"Falta el proceso '{PROCESS_CODE}' en el catálogo de procesos de producción.")

    in_kg = (Decimal(plan.total_grams) / THOUSAND).quantize(QTY)
    out_kg = (Decimal(plan.output_grams) / THOUSAND).quantize(QTY)
    waste_kg = (Decimal(plan.waste_grams) / THOUSAND).quantize(QTY)
    notes = " | ".join(x for x in (
        f"Reempaque de {plan.bags} bolsa(s) del lote {src_batch.batch_code}.",
        f"Merma: {plan.waste_grams} g." if plan.waste_grams else None,
        req.notes.strip() if req.notes and req.notes.strip() else None,
    ) if x)
    currency = src_batch.currency

    order = ProductionOrder(
        order_number=f"RP-{picked:%y%m%d}-{uuid.uuid4().hex[:6].upper()}",
        status="COMPLETED", planned_start_date=picked.date(), started_at=picked, completed_at=picked,
        total_input_cost=built["total_cost"], total_process_cost=Decimal(0), total_overhead_cost=Decimal(0),
        total_cost=built["total_cost"], output_quantity_base=out_kg, waste_quantity_base=waste_kg,
        yield_pct=(out_kg / in_kg).quantize(Decimal("0.000001")) if in_kg else None,
        currency=currency, notes=notes, created_by_id=created_by_id, updated_by_id=created_by_id,
    )
    session.add(order)
    session.flush()

    execution = ProcessExecution(
        production_order_id=order.id, process_id=process.id, sequence_no=1,
        executor_type="INTERNAL", executor_party_id=None, location_id=location.id, status="DONE",
        sent_at=picked, started_at=picked, finished_at=picked, received_at=picked,
        input_quantity_base=in_kg, output_quantity_base=out_kg, waste_quantity_base=waste_kg,
        yield_pct=order.yield_pct, computed_cost=Decimal(0), currency=currency, notes=notes,
        created_by_id=created_by_id, updated_by_id=created_by_id,
    )
    session.add(execution)
    session.flush()

    def consume(product, batch_id, loc, qty, execution_id, label):
        res = resolve_outbound_cost(session, product.id, batch_id, loc.id, qty)
        row = ProductionInput(
            production_order_id=order.id, process_execution_id=execution_id, product_id=product.id,
            batch_id=batch_id, quantity=qty, unit_id=product.base_unit_id, quantity_base=qty,
            unit_cost=res.unit_cost, total_cost=res.total_cost, currency=currency,
            consumed_at=picked, notes=label,
        )
        session.add(row)
        session.flush()
        try:
            mv = create_production_input_movement(
                session, product_id=product.id, location_id=loc.id, quantity=qty,
                unit_id=product.base_unit_id, quantity_base=qty, batch_id=batch_id,
                reference_id=row.id, occurred_at=picked, created_by_id=created_by_id, notes=label,
            )
        except InventoryError as exc:
            raise RepackError(str(exc)) from exc
        row.movement_id = mv.id

    consume(src_product, src_batch.id, location, Decimal(plan.bags), execution.id, "Bolsa grande abierta para reempaque.")
    for s in built["supplies"]:
        consume(s["product"], s["batch_id"], s["location"], s["quantity"], None, "Insumo de reempaque.")

    created = []
    for row in built["outputs"]:
        prod = row["product"]
        child = Batch(
            batch_code=row["code"], product_id=prod.id, batch_type="PRODUCED",
            origin_party_id=src_batch.origin_party_id, origin_address_id=src_batch.origin_address_id,
            farm_name=src_batch.farm_name, municipality_name=src_batch.municipality_name,
            harvest_year=src_batch.harvest_year, harvest_period=src_batch.harvest_period,
            production_order_id=order.id, initial_quantity=Decimal(row["units"]),
            unit_id=prod.base_unit_id, unit_cost=row["unit_cost"], currency=currency,
            humidity_pct=src_batch.humidity_pct, cupping_score=src_batch.cupping_score,
            production_date=picked.date(), status="ACTIVE",
            created_by_id=created_by_id, updated_by_id=created_by_id,
        )
        session.add(child)
        session.flush()
        session.add(BatchLineage(
            child_batch_id=child.id, parent_batch_id=src_batch.id,
            quantity_consumed=(Decimal(plan.bags) * row["share"]).quantize(QTY, rounding=ROUND_HALF_UP) or QTY,
            unit_id=src_product.base_unit_id, contribution_pct=Decimal(1), production_order_id=order.id,
        ))
        out = ProductionOutput(
            production_order_id=order.id, process_execution_id=execution.id, product_id=prod.id,
            batch_id=child.id, quantity=Decimal(row["units"]), unit_id=prod.base_unit_id,
            quantity_base=Decimal(row["units"]), output_kind="MAIN",
            cost_allocation_pct=row["share"].quantize(Decimal("0.000001")),
            allocated_cost=row["allocated_cost"], unit_cost=row["unit_cost"], currency=currency,
            location_id=location.id, produced_at=picked,
        )
        session.add(out)
        session.flush()
        try:
            mv = create_production_output_movement(
                session, product_id=prod.id, location_id=location.id, quantity=Decimal(row["units"]),
                unit_id=prod.base_unit_id, quantity_base=Decimal(row["units"]), batch_id=child.id,
                unit_cost=row["unit_cost"], total_cost=row["allocated_cost"], reference_id=out.id,
                occurred_at=picked, created_by_id=created_by_id, notes="Reempaque.",
            )
        except InventoryError as exc:
            raise RepackError(str(exc)) from exc
        out.movement_id = mv.id
        created.append({"batch_code": child.batch_code, "product": prod.name, "units": row["units"]})

    session.flush()
    return {"order_id": order.id, "order_number": order.order_number, "created": created,
            "samples": plan.samples, "waste_grams": plan.waste_grams}


def supply_stock(session: Session) -> list[dict[str, Any]]:
    """Insumos disponibles (bolsas, etiquetas, stickers) con saldo en bodega."""
    rows = session.execute(
        select(
            InventoryBalance.product_id.label("product_id"),
            InventoryBalance.batch_id.label("batch_id"),
            InventoryBalance.location_id.label("location_id"),
            InventoryBalance.quantity_base.label("quantity"),
            Product.name.label("product_name"),
            InventoryLocation.code.label("location_code"),
            Batch.batch_code.label("batch_code"),
        )
        .join(Product, Product.id == InventoryBalance.product_id)
        .join(InventoryLocation, InventoryLocation.id == InventoryBalance.location_id)
        .outerjoin(Batch, Batch.id == InventoryBalance.batch_id)
        .where(
            Product.is_active.is_(True),
            Product.product_kind.in_(("SUPPLY", "RAW_MATERIAL")),
            ~Product.name.ilike("%pergamino%"),
            InventoryLocation.location_type == "WAREHOUSE",
            InventoryBalance.quantity_base > 0,
        )
        .order_by(Product.name, Batch.batch_code)
    ).mappings().all()
    return [dict(r) for r in rows]
