"""Maquila en dos fases: entrega del pergamino y recolección del café empacado.

La lógica de negocio está en app/services/maquila_service.py. Estas rutas solo
leen formularios, llaman al servicio y confirman la transacción una única vez.
"""
import secrets
import uuid
from datetime import date, datetime
from decimal import Decimal

from flask import abort, current_app, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.auth.decorators import require_role
from app.extensions import db
from app.maquila import maquila_bp
from app.maquila.domain import forecast
from app.maquila.forms import (
    COL_TZ,
    FormError,
    choices,
    parse_delivery,
    parse_pickup,
)
from app.maquila.service import history
from app.models.batch import Batch
from app.models.inventory import InventoryBalance, InventoryLocation
from app.models.party import Party
from app.models.product import Product
from app.models.production import (
    PRODUCTION_COST_TYPES,
    WASTE_TYPES,
    ProcessExecution,
    ProductionOrder,
    ProductionProcess,
)
from app.models.unit import UnitOfMeasure
from app.services.inventory_service import InventoryError
from app.services.maquila_service import (
    complete_maquila_pickup,
    get_maquila_timeline,
    list_orders_in_maquila,
    preview_maquila_pickup,
    start_maquila_delivery,
)
from app.services.production_service import (
    ProductionConfirmationError,
    ProductionPreviewValidationError,
)

HEADERS = {"Cache-Control": "no-store", "Vary": "HX-Request"}
EXPECTED_ERRORS = (
    ValueError,  # incluye FormError y MaquilaError
    ArithmeticError,
    InventoryError,
    ProductionConfirmationError,
    ProductionPreviewValidationError,
)
ROLES = ("INVENTARIO", "ADMIN")


# ---------------------------------------------------------------------------
# Utilidades
# ---------------------------------------------------------------------------


def writes_enabled() -> bool:
    """Interruptor de seguridad: sin él las pantallas solo consultan y calculan."""
    return bool(current_app.config.get("MAQUILA_DELIVERY_ENABLED", False))


def csrf() -> str:
    if "maquila_csrf" not in session:
        session["maquila_csrf"] = secrets.token_urlsafe(32)
    return session["maquila_csrf"]


def csrf_ok() -> bool:
    return secrets.compare_digest(request.form.get("csrf", ""), session.get("maquila_csrf", "!"))


def error_page(message: str, status: int):
    return render_template("maquila/error.html", message=message), status, HEADERS


def alert(message: str):
    """Aviso para fragmentos HTMX. Devuelve 200 porque HTMX no intercambia respuestas 4xx."""
    return render_template("maquila/_alert.html", message=message), 200, HEADERS


def find_order_in_maquila(order_id: int) -> dict:
    for order in list_orders_in_maquila(db.session):
        if order["order_id"] == order_id:
            return order
    abort(404)


def source_batch_ids(order: dict) -> set[int]:
    return {int(s["batch_id"]) for s in order["sources"]}


# ---------------------------------------------------------------------------
# Formato para las plantillas (pesos colombianos)
# ---------------------------------------------------------------------------


def _blank(value) -> bool:
    return value is None or value == "" or type(value).__name__ == "Undefined"


def _number(value, places: int, *, strip: bool = False) -> str:
    try:
        number = Decimal(str(value))
    except Exception:
        return "—"
    text = f"{number:,.{places}f}"
    if strip and "." in text:
        text = text.rstrip("0").rstrip(".")
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


@maquila_bp.app_template_filter("mq_cop")
def mq_cop(value):
    return "—" if _blank(value) else "$ " + _number(value, 0)


@maquila_bp.app_template_filter("mq_kg")
def mq_kg(value):
    return "—" if _blank(value) else _number(value, 4, strip=True) + " kg"


@maquila_bp.app_template_filter("mq_num")
def mq_num(value):
    return "—" if _blank(value) else _number(value, 4, strip=True)


@maquila_bp.app_template_filter("mq_pct")
def mq_pct(value):
    """Recibe un porcentaje ya expresado en 0-100 (por ejemplo '54.40')."""
    return "—" if _blank(value) else _number(value, 1, strip=True) + " %"


@maquila_bp.app_template_filter("mq_frac")
def mq_frac(value):
    """Recibe una fracción (0.544) y la muestra como porcentaje."""
    if _blank(value):
        return "—"
    try:
        return _number(Decimal(str(value)) * 100, 1, strip=True) + " %"
    except Exception:
        return "—"


@maquila_bp.app_template_filter("mq_date")
def mq_date(value):
    if _blank(value) or not value:
        return "—"
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)[:10]
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(COL_TZ)
    return parsed.strftime("%d/%m/%Y")


@maquila_bp.app_template_filter("mq_datetime")
def mq_datetime(value):
    if _blank(value) or not value:
        return "—"
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    except ValueError:
        return str(value)[:16]
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(COL_TZ)
    return parsed.strftime("%d/%m/%Y %H:%M")


# ---------------------------------------------------------------------------
# Catálogos
# ---------------------------------------------------------------------------


def delivery_catalog() -> dict:
    locations = db.session.scalars(
        select(InventoryLocation).where(InventoryLocation.is_active.is_(True))
    ).all()
    return dict(
        origins=[x for x in locations if x.location_type == "WAREHOUSE"],
        processors=[x for x in locations if x.location_type == "PROCESSOR" and x.party_id],
        processes=db.session.scalars(
            select(ProductionProcess).where(ProductionProcess.is_active.is_(True))
        ).all(),
        batches=db.session.execute(
            select(
                Batch.id.label("id"),
                Batch.batch_code.label("batch_code"),
                Product.name.label("product_name"),
                Batch.initial_quantity.label("initial_quantity"),
                InventoryBalance.location_id.label("location_id"),
                InventoryBalance.quantity_base.label("available_quantity"),
            )
            .join(Product, Product.id == Batch.product_id)
            .join(
                InventoryBalance,
                (InventoryBalance.batch_id == Batch.id)
                & (InventoryBalance.product_id == Product.id),
            )
            .join(UnitOfMeasure, UnitOfMeasure.id == Product.base_unit_id)
            .where(
                Batch.status == "ACTIVE",
                Product.is_active.is_(True),
                Product.product_kind == "RAW_MATERIAL",
                UnitOfMeasure.code == "KG",
                Batch.unit_id == Product.base_unit_id,
                InventoryBalance.quantity_base > 0,
            )
            .order_by(Batch.batch_code, InventoryBalance.location_id)
        )
        .mappings()
        .all(),
    )


def pickup_catalog(order: dict) -> dict:
    ids = list(source_batch_ids(order))
    source_products = (
        db.session.scalars(select(Batch.product_id).where(Batch.id.in_(ids))).all() if ids else []
    )
    stock_query = (
        select(
            InventoryBalance.product_id.label("product_id"),
            InventoryBalance.batch_id.label("batch_id"),
            InventoryBalance.location_id.label("location_id"),
            InventoryBalance.quantity_base.label("quantity_base"),
            Product.name.label("product_name"),
            Batch.batch_code.label("batch_code"),
            InventoryLocation.code.label("location_code"),
        )
        .join(Product, Product.id == InventoryBalance.product_id)
        .outerjoin(Batch, Batch.id == InventoryBalance.batch_id)
        .join(InventoryLocation, InventoryLocation.id == InventoryBalance.location_id)
        .where(
            Product.is_active.is_(True),
            Product.product_kind != "FINISHED",
            ~Product.name.ilike("%pergamino%"),
            InventoryBalance.quantity_base > 0,
        )
        .order_by(Product.name, Batch.batch_code)
    )
    if source_products:
        stock_query = stock_query.where(Product.id.notin_(source_products))

    locations = db.session.scalars(
        select(InventoryLocation)
        .where(InventoryLocation.is_active.is_(True), InventoryLocation.location_type == "WAREHOUSE")
        .order_by(InventoryLocation.code)
    ).all()
    now_local = datetime.now(COL_TZ).strftime("%Y-%m-%dT%H:%M")
    return dict(
        output_products=db.session.scalars(
            select(Product)
            .where(Product.is_active.is_(True), Product.product_kind == "FINISHED")
            .order_by(Product.name)
        ).all(),
        supply_stock=db.session.execute(stock_query).mappings().all(),
        destinations=locations,
        parties=db.session.scalars(
            (
                select(Party).where(Party.is_active.is_(True))
                if hasattr(Party, "is_active")
                else select(Party)
            ).order_by(Party.legal_name)
        ).all(),
        waste_types=choices(WASTE_TYPES),
        cost_types=choices(PRODUCTION_COST_TYPES),
        now_local=now_local,
    )


# ---------------------------------------------------------------------------
# Tablero y detalle
# ---------------------------------------------------------------------------


@maquila_bp.get("/produccion/maquilas")
@login_required
@require_role(*ROLES)
def board():
    in_maquila = list_orders_in_maquila(db.session)
    recent = (
        db.session.execute(
            select(
                ProductionOrder.id.label("id"),
                ProductionOrder.order_number.label("order_number"),
                ProductionOrder.started_at.label("started_at"),
            )
            .join(ProcessExecution, ProcessExecution.production_order_id == ProductionOrder.id)
            .where(
                ProcessExecution.executor_type == "EXTERNAL",
                ProductionOrder.status == "COMPLETED",
            )
            .distinct()
            .order_by(ProductionOrder.id.desc())
            .limit(15)
        )
        .mappings()
        .all()
    )
    total_kg = sum((Decimal(str(o["delivered_kg"])) for o in in_maquila), Decimal(0))
    return (
        render_template(
            "maquila/board.html",
            in_maquila=in_maquila,
            recent=recent,
            total_kg=total_kg,
            writes=writes_enabled(),
        ),
        200,
        HEADERS,
    )


@maquila_bp.get("/produccion/maquilas/<int:order_id>")
@login_required
@require_role(*ROLES)
def detail(order_id: int):
    try:
        timeline = get_maquila_timeline(db.session, order_id)
    except EXPECTED_ERRORS as exc:
        return error_page(str(exc), 404)
    return (
        render_template("maquila/detail.html", t=timeline, writes=writes_enabled()),
        200,
        HEADERS,
    )


# ---------------------------------------------------------------------------
# Fase 1: entrega
# ---------------------------------------------------------------------------


@maquila_bp.get("/produccion/maquilas/nueva")
@login_required
@require_role(*ROLES)
def new():
    return (
        render_template(
            "maquila/new.html",
            **delivery_catalog(),
            csrf=csrf(),
            today=date.today().isoformat(),
            number="MQ-" + uuid.uuid4().hex[:20],
            writes=writes_enabled(),
        ),
        200,
        HEADERS,
    )


@maquila_bp.post("/produccion/maquilas/pronostico")
@login_required
@require_role(*ROLES)
def preview():
    try:
        data = parse_delivery(request.form, db.session, number="MQ-PREVIEW")
        past = history(db.session, data.request.executor_party_id, data.request.process_id)
        estimate = forecast(data.total_kg, past, data.presentations, data.quote)
    except EXPECTED_ERRORS as exc:
        return alert(str(exc))
    return (
        render_template("maquila/forecast.html", f=estimate, due_on=data.due_on.isoformat()),
        200,
        HEADERS,
    )


@maquila_bp.post("/produccion/maquilas/entregar")
@login_required
@require_role(*ROLES)
def submit():
    if not writes_enabled() or not csrf_ok():
        abort(403)
    if request.form.get("confirmed") != "yes":
        abort(400)
    number = request.form.get("number", "")
    if not number.startswith("MQ-") or len(number) > 30:
        return error_page("Número de orden inválido.", 422)
    try:
        data = parse_delivery(request.form, db.session, number=number)
        result = start_maquila_delivery(db.session, data.request, created_by_id=current_user.id)
        db.session.commit()
        return redirect(url_for("maquila.detail", order_id=result["order_id"]), code=303)
    except EXPECTED_ERRORS as exc:
        db.session.rollback()
        return error_page(str(exc), 422)
    except IntegrityError:
        db.session.rollback()
        return error_page("La orden ya existe. No se registró ningún movimiento.", 409)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Entrega de maquila revertida")
        return error_page("No se guardó la entrega. Revisa si la orden ya existe antes de reintentar.", 500)


# ---------------------------------------------------------------------------
# Fase 2: recolección
# ---------------------------------------------------------------------------


@maquila_bp.get("/produccion/maquilas/<int:order_id>/recoleccion")
@login_required
@require_role(*ROLES)
def pickup_form(order_id: int):
    order = find_order_in_maquila(order_id)
    return (
        render_template(
            "maquila/pickup.html",
            order=order,
            **pickup_catalog(order),
            csrf=csrf(),
            writes=writes_enabled(),
        ),
        200,
        HEADERS,
    )


@maquila_bp.post("/produccion/maquilas/<int:order_id>/recoleccion/vista-previa")
@login_required
@require_role(*ROLES)
def pickup_preview(order_id: int):
    order = find_order_in_maquila(order_id)
    try:
        pickup = parse_pickup(request.form, source_batch_ids=source_batch_ids(order))
        plan = preview_maquila_pickup(db.session, order_id, pickup)
    except EXPECTED_ERRORS as exc:
        return alert(str(exc))
    return render_template("maquila/_pickup_preview.html", p=plan), 200, HEADERS


@maquila_bp.post("/produccion/maquilas/<int:order_id>/recoleccion")
@login_required
@require_role(*ROLES)
def pickup_submit(order_id: int):
    if not writes_enabled() or not csrf_ok():
        abort(403)
    if request.form.get("confirmed") != "yes":
        abort(400)
    order = find_order_in_maquila(order_id)
    try:
        pickup = parse_pickup(request.form, source_batch_ids=source_batch_ids(order))
        complete_maquila_pickup(db.session, order_id, pickup, created_by_id=current_user.id)
        db.session.commit()
        return redirect(url_for("maquila.detail", order_id=order_id), code=303)
    except EXPECTED_ERRORS as exc:
        db.session.rollback()
        return error_page(str(exc), 422)
    except IntegrityError:
        db.session.rollback()
        return error_page(
            "Algún código de lote ya existe. No se registró ningún movimiento de inventario.", 409
        )
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Recolección de maquila revertida")
        return error_page("No se guardó la recolección. La transacción fue revertida.", 500)
