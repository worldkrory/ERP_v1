"""Reempaque: bolsa grande -> bolsas pequeñas y muestras. Se registra en el blueprint de maquila.

La lógica está en app/services/repack_service.py. Estas rutas leen el formulario,
llaman al servicio y confirman la transacción una única vez.
"""
from datetime import datetime
from decimal import Decimal, InvalidOperation

from flask import abort, current_app, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.auth.decorators import require_role
from app.extensions import db
from app.maquila import maquila_bp
from app.maquila.forms import COL_TZ
from app.maquila.repack_domain import RETAIL_SIZES, RepackError
from app.maquila.routes import (
    EXPECTED_ERRORS,
    HEADERS,
    ROLES,
    alert,
    csrf,
    csrf_ok,
    error_page,
    writes_enabled,
)
from app.services.repack_service import (
    RepackRequest,
    RepackSupply,
    complete_repack,
    preview_repack,
    repack_catalog,
    repack_sources,
    supply_stock,
)

SUPPLY_ROWS = 6


def _int(value: str, label: str) -> int:
    text = (value or "").strip()
    if text == "":
        return 0
    if not text.isdigit():
        raise RepackError(f"'{label}' debe ser un número entero.")
    return int(text)


def _parse(form, batch_id: int, location_id: int) -> RepackRequest:
    bags = _int(form.get("bags"), "Bolsas grandes")
    counts = {g: _int(form.get(f"qty_{g}"), f"Bolsas de {g} g") for g in RETAIL_SIZES}
    raw = (form.get("picked_at") or "").strip()
    try:
        picked = datetime.strptime(raw, "%Y-%m-%dT%H:%M").replace(tzinfo=COL_TZ)
    except ValueError as exc:
        raise RepackError("Indica la fecha y hora del reempaque.") from exc

    supplies = []
    keys, quantities = form.getlist("supply_key"), form.getlist("supply_qty")
    for key, qty in zip(keys, quantities):
        if not key or not (qty or "").strip():
            continue
        try:
            product_id, batch, loc = key.split(":")
            quantity = Decimal(qty.strip().replace(",", "."))
            supplies.append(RepackSupply(int(product_id), None if batch == "0" else int(batch),
                                         int(loc), quantity))
        except (ValueError, InvalidOperation) as exc:
            raise RepackError("Revisa las cantidades de los insumos.") from exc
    return RepackRequest(batch_id=batch_id, location_id=location_id, bags=bags, counts=counts,
                         picked_at=picked, supplies=tuple(supplies), notes=form.get("notes"))


def _form_page(batch_id, location_id, *, plan=None, values=None, message=None, status=200):
    cat = repack_catalog(db.session, batch_id, location_id)
    return render_template(
        "maquila/repack.html", cat=cat, plan=plan, values=values or {}, message=message,
        supplies=supply_stock(db.session), supply_rows=SUPPLY_ROWS, csrf=csrf(),
        writes=writes_enabled(), now_local=datetime.now(COL_TZ).strftime("%Y-%m-%dT%H:%M"),
        batch_id=batch_id, location_id=location_id,
    ), status, HEADERS


@maquila_bp.get("/produccion/maquilas/reempaque")
@login_required
@require_role(*ROLES)
def repack_index():
    return render_template(
        "maquila/repack_index.html", sources=repack_sources(db.session),
        done=request.args.get("hecho"), writes=writes_enabled(),
    ), 200, HEADERS


@maquila_bp.get("/produccion/maquilas/reempaque/<int:batch_id>/<int:location_id>")
@login_required
@require_role(*ROLES)
def repack_form(batch_id: int, location_id: int):
    try:
        return _form_page(batch_id, location_id)
    except EXPECTED_ERRORS as exc:
        return error_page(str(exc), 404)


@maquila_bp.post("/produccion/maquilas/reempaque/<int:batch_id>/<int:location_id>/vista-previa")
@login_required
@require_role(*ROLES)
def repack_preview(batch_id: int, location_id: int):
    values = request.form.to_dict(flat=True)
    values["supply_pairs"] = list(zip(request.form.getlist("supply_key"), request.form.getlist("supply_qty")))
    try:
        plan = preview_repack(db.session, _parse(request.form, batch_id, location_id))
    except EXPECTED_ERRORS as exc:
        return _form_page(batch_id, location_id, values=values, message=str(exc), status=200)
    return _form_page(batch_id, location_id, plan=plan, values=values)


@maquila_bp.post("/produccion/maquilas/reempaque/<int:batch_id>/<int:location_id>/confirmar")
@login_required
@require_role(*ROLES)
def repack_submit(batch_id: int, location_id: int):
    if not writes_enabled() or not csrf_ok():
        abort(403)
    if request.form.get("confirmed") != "yes":
        abort(400)
    try:
        data = _parse(request.form, batch_id, location_id)
        result = complete_repack(db.session, data, created_by_id=current_user.id)
        db.session.commit()
        return redirect(url_for("maquila.repack_index", hecho=result["order_number"]), code=303)
    except EXPECTED_ERRORS as exc:
        db.session.rollback()
        return error_page(str(exc), 422)
    except IntegrityError:
        db.session.rollback()
        return error_page("Algún código de lote ya existe. No se registró ningún movimiento.", 409)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Reempaque revertido")
        return error_page("No se guardó el reempaque. La transacción fue revertida.", 500)
