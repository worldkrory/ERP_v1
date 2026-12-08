"""Catálogo de productos: listado y edición con perfil de café.

No crea tablas ni exige migraciones: edita Product y CoffeeProfile existentes.
Solo se escribe en la base cuando alguien pulsa "Guardar cambios".
"""
from __future__ import annotations

import secrets
from decimal import Decimal

from flask import abort, current_app, redirect, render_template, request, session, url_for
from flask_login import current_user, login_required
from sqlalchemy import distinct, exists, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload

from app.auth.decorators import require_role
from app.catalog import catalog_bp
from app.catalog.product_fields import (
    COSTING_LABELS,
    GRIND_LABELS,
    KIND_LABELS,
    PROCESS_LABELS,
    ROAST_LABELS,
    STRUCTURAL,
    CatalogValidationError,
    parse_product_form,
    profile_gaps,
    version_of,
)
from app.extensions import db
from app.models.batch import Batch
from app.models.inventory import InventoryMovement
from app.models.product import CoffeeProfile, Product, ProductCategory
from app.models.unit import UnitOfMeasure

HEADERS = {"Cache-Control": "no-store"}
PRODUCT_FIELDS = (
    "name", "description", "category_id", "sales_unit_id", "purchase_unit_id",
    "is_sellable", "is_purchasable", "is_produced", "is_active",
    "costing_method", "weight_kg", "min_stock", "barcode",
)
PROFILE_FIELDS = (
    "variety", "process_method", "roast_level", "grind_type", "altitude_min_masl",
    "altitude_max_masl", "cupping_score", "sensory_notes", "packaging_grams",
)
FLAGS = ("is_sellable", "is_purchasable", "is_produced", "is_active")
NOTICES = {
    "eliminado": "Producto eliminado del catálogo.",
    "archivado": (
        "El producto tiene historial o registros asociados, así que se archivó: "
        "ya no aparece en el catálogo y su historial se conserva."
    ),
}


def _csrf() -> str:
    if "catalog_csrf" not in session:
        session["catalog_csrf"] = secrets.token_urlsafe(32)
    return session["catalog_csrf"]


def _text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return format(value, "f")
    return str(value)


def _profile_dict(profile) -> dict:
    return {name: (getattr(profile, name) if profile is not None else None) for name in PROFILE_FIELDS}


def _snapshot(product, profile) -> dict:
    data = {name: getattr(product, name) for name in PRODUCT_FIELDS + STRUCTURAL}
    data.update({"profile_" + key: value for key, value in _profile_dict(profile).items()})
    data["updated_at"] = product.updated_at.isoformat() if product.updated_at else None
    return data


def _load(product_id: int, *, lock: bool = False) -> Product:
    statement = (
        select(Product)
        .options(selectinload(Product.coffee_profile))
        .where(Product.id == product_id)
    )
    if lock:
        statement = statement.execution_options(populate_existing=True).with_for_update()
    product = db.session.scalars(statement).first()
    if product is None:
        abort(404)
    return product


def _has_history(product_id: int) -> bool:
    movement = db.session.scalar(select(exists().where(InventoryMovement.product_id == product_id)))
    batch = db.session.scalar(select(exists().where(Batch.product_id == product_id)))
    return bool(movement or batch)


def _options(product: Product):
    keep_units = {product.base_unit_id, product.purchase_unit_id, product.sales_unit_id} - {None}
    units = [
        unit for unit in db.session.scalars(select(UnitOfMeasure).order_by(UnitOfMeasure.code)).all()
        if unit.is_active or unit.id in keep_units
    ]
    categories = [
        item for item in db.session.scalars(select(ProductCategory).order_by(ProductCategory.name)).all()
        if item.is_active or item.id == product.category_id
    ]
    varieties = [
        value for value in db.session.scalars(
            select(distinct(CoffeeProfile.variety))
            .where(CoffeeProfile.variety.is_not(None))
            .order_by(CoffeeProfile.variety)
        ).all() if value
    ]
    return units, categories, varieties


def _form_values(product: Product, profile) -> dict:
    values = {name: _text(getattr(product, name)) for name in (
        "sku", "name", "description", "product_kind", "category_id", "base_unit_id",
        "purchase_unit_id", "sales_unit_id", "costing_method", "weight_kg", "min_stock", "barcode",
    )}
    values.update({name: _text(value) for name, value in _profile_dict(profile).items()})
    return values


def _render_edit(product, *, posted=None, errors=None, status=200, saved=False):
    profile = product.coffee_profile
    locked = _has_history(product.id)
    units, categories, varieties = _options(product)
    values = _form_values(product, profile)
    flags = {name: bool(getattr(product, name)) for name in FLAGS}
    flags["tracks_batches"] = bool(product.tracks_batches)
    if posted is not None:
        values.update({key: posted.get(key, "") for key in values if key not in (
            "sku", "product_kind", "base_unit_id") or not locked})
        for name in FLAGS:
            flags[name] = name in posted
        if not locked:
            flags["tracks_batches"] = "tracks_batches" in posted
    return render_template(
        "catalog/product_edit.html",
        product=product, values=values, flags=flags, locked=locked,
        unit_options=[(unit.id, unit.code) for unit in units],
        category_options=[(item.id, item.name) for item in categories],
        varieties=varieties,
        kinds=KIND_LABELS, costing=COSTING_LABELS, processes=PROCESS_LABELS,
        roasts=ROAST_LABELS, grinds=GRIND_LABELS,
        csrf=_csrf(), version=version_of(_snapshot(product, profile)),
        errors=errors or [], saved=saved,
    ), status, HEADERS


@catalog_bp.get("/catalogo/productos")
@login_required
@require_role("INVENTARIO", "COMPRAS", "ADMIN")
def products_list():
    query = (request.args.get("q") or "").strip()[:80]
    kind = request.args.get("kind") or ""
    only_gaps = request.args.get("incompletos") == "1"

    statement = select(Product).options(selectinload(Product.coffee_profile)).order_by(Product.name)
    if query:
        pattern = "%" + query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        statement = statement.where(or_(
            Product.name.ilike(pattern, escape="\\"),
            Product.sku.ilike(pattern, escape="\\"),
        ))
    if kind in KIND_LABELS:
        statement = statement.where(Product.product_kind == kind)

    show_archived = request.args.get("archivados") == "1"
    if not show_archived:
        statement = statement.where(Product.is_active.is_(True))

    products = db.session.scalars(statement.limit(501)).all()
    truncated = len(products) > 500
    rows = []
    for product in products[:500]:
        profile = _profile_dict(product.coffee_profile)
        rows.append({"p": product, "profile": profile, "gaps": profile_gaps(product.product_kind, profile)})
    gap_total = sum(1 for row in rows if row["gaps"])
    if only_gaps:
        rows = [row for row in rows if row["gaps"]]

    return render_template(
        "catalog/products_list.html",
        rows=rows, q=query, kind=kind, only_gaps=only_gaps, kinds=KIND_LABELS,
        grinds=GRIND_LABELS, gap_total=gap_total, truncated=truncated,
        notice=NOTICES.get(request.args.get("aviso")), show_archived=show_archived,
    ), 200, HEADERS


@catalog_bp.route("/catalogo/productos/<int:product_id>/editar", methods=["GET", "POST"])
@login_required
@require_role("INVENTARIO", "ADMIN")
def product_edit(product_id: int):
    if request.method == "GET":
        product = _load(product_id)
        return _render_edit(product, saved=request.args.get("saved") == "1")

    expected = session.get("catalog_csrf", "")
    supplied = request.form.get("csrf", "")
    if not expected or not secrets.compare_digest(expected, supplied):
        abort(403)

    product = _load(product_id, lock=True)
    posted = request.form.to_dict()
    try:
        if request.form.get("version") != version_of(_snapshot(product, product.coffee_profile)):
            db.session.rollback()
            product = _load(product_id)
            return _render_edit(product, errors=[
                "Este producto cambió desde que abriste la pantalla. No se guardó nada; "
                "revisa los valores actuales y vuelve a intentarlo."], status=409)

        locked = _has_history(product.id)
        all_units = db.session.scalars(select(UnitOfMeasure)).all()
        categories = db.session.scalars(select(ProductCategory.id)).all()
        parsed, parsed_profile, has_profile_data = parse_product_form(
            request.form,
            structural_locked=locked,
            current={key: getattr(product, key) for key in STRUCTURAL},
            unit_dimensions={unit.id: unit.dimension for unit in all_units},
            category_ids=set(categories),
        )

        for key, value in parsed.items():
            setattr(product, key, value)
        profile = product.coffee_profile
        if profile is None and has_profile_data:
            profile = CoffeeProfile()
            product.coffee_profile = profile
        if profile is not None:
            for key, value in parsed_profile.items():
                setattr(profile, key, value)
        product.updated_by_id = current_user.id
        db.session.flush()
        db.session.commit()
        current_app.logger.info(
            "PRODUCT_EDIT actor=%s product=%s sku=%s", current_user.id, product_id, product.sku
        )
        return redirect(url_for("catalog.product_edit", product_id=product_id, saved=1), code=303)

    except CatalogValidationError as exc:
        db.session.rollback()
        return _render_edit(_load(product_id), posted=posted, errors=exc.messages, status=422)
    except IntegrityError:
        db.session.rollback()
        return _render_edit(_load(product_id), posted=posted, status=409, errors=[
            "No se guardó: el SKU o el código de barras ya existe en otro producto, "
            "o hay una regla de integridad que no se cumple."])
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Error al editar el producto %s", product_id)
        return _render_edit(_load(product_id), posted=posted, status=503, errors=[
            "No se pudo guardar por un error de base de datos. Revisa el producto antes de reintentar."])


@catalog_bp.post("/catalogo/productos/<int:product_id>/eliminar")
@login_required
@require_role("ADMIN")
def product_delete(product_id: int):
    expected = session.get("catalog_csrf", "")
    supplied = request.form.get("csrf", "")
    if not expected or not secrets.compare_digest(expected, supplied):
        abort(403)

    product = _load(product_id, lock=True)
    typed = (request.form.get("confirm_sku") or "").strip().upper()
    if typed != product.sku.upper():
        db.session.rollback()
        return _render_edit(_load(product_id), status=422, errors=[
            "Para eliminar, escribe el SKU exacto del producto."])

    sku = product.sku
    outcome = "archivado"
    try:
        if not _has_history(product.id):
            try:
                with db.session.begin_nested():
                    db.session.delete(product)
                    db.session.flush()
                outcome = "eliminado"
            except IntegrityError:
                outcome = "archivado"

        if outcome == "archivado":
            product = _load(product_id)
            product.is_active = False
            product.updated_by_id = current_user.id

        db.session.commit()
        current_app.logger.info(
            "PRODUCT_%s actor=%s product=%s sku=%s",
            outcome.upper(), current_user.id, product_id, sku,
        )
        return redirect(url_for("catalog.products_list", aviso=outcome), code=303)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Error al eliminar el producto %s", product_id)
        return _render_edit(_load(product_id), status=503, errors=[
            "No se pudo completar la acción por un error de base de datos."])