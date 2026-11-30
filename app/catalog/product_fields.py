"""Validaciones puras del catálogo de productos.

No importa Flask ni SQLAlchemy: se puede probar sin base de datos.
Los valores permitidos replican app/models/product.py (rama dev).
"""
from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from decimal import Decimal, InvalidOperation

KIND_LABELS = {
    "FINISHED": "Producto terminado",
    "RAW_MATERIAL": "Materia prima",
    "SEMI_FINISHED": "Semielaborado",
    "SUPPLY": "Insumo o empaque",
    "SERVICE": "Servicio",
}
COSTING_LABELS = {
    "SYSTEM_DEFAULT": "Predeterminado del sistema",
    "SPECIFIC_BATCH": "Por lote específico",
    "WEIGHTED_AVERAGE": "Promedio ponderado",
}
PROCESS_LABELS = {
    "LAVADO": "Lavado", "HONEY": "Honey", "NATURAL": "Natural",
    "ANAEROBICO": "Anaeróbico", "OTRO": "Otro",
}
ROAST_LABELS = {
    "CLARO": "Claro", "MEDIO": "Medio", "MEDIO_OSCURO": "Medio oscuro", "OSCURO": "Oscuro",
}
GRIND_LABELS = {
    "GRANO": "En grano", "GRUESO": "Molido grueso", "MEDIO": "Molido medio",
    "FINO": "Molido fino", "EXPRESO": "Molido expreso",
}
STRUCTURAL = ("sku", "product_kind", "base_unit_id", "tracks_batches")
SKU_RE = re.compile(r"[A-Z0-9][A-Z0-9._-]{1,39}")
THOUSANDS_RE = re.compile(r"\d{1,3}(\.\d{3})+")
BIG = Decimal("999999999999")


class CatalogValidationError(ValueError):
    """Error de validación con una o varias frases en español."""

    def __init__(self, messages):
        self.messages = [messages] if isinstance(messages, str) else list(messages)
        super().__init__(" ".join(self.messages))


def _clean(value) -> str:
    return "" if value is None else str(value).strip()


def normalize_variety(value) -> str:
    text = unicodedata.normalize("NFKD", _clean(value))
    text = "".join(c for c in text if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", text).strip().upper()


class _Collector:
    def __init__(self):
        self.errors: list[str] = []

    def run(self, fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CatalogValidationError as exc:
            self.errors.extend(exc.messages)
            return None


def _text(form, name, label, *, maximum, required=False):
    value = _clean(form.get(name))
    if not value:
        if required:
            raise CatalogValidationError(f"{label}: es obligatorio.")
        return None
    if len(value) > maximum:
        raise CatalogValidationError(f"{label}: máximo {maximum} caracteres.")
    return value


def _integer(form, name, label, *, low, high):
    value = _clean(form.get(name))
    if not value:
        return None
    if not re.fullmatch(r"[0-9]+", value):
        raise CatalogValidationError(f"{label}: usa un número entero.")
    number = int(value)
    if not low <= number <= high:
        raise CatalogValidationError(f"{label}: debe estar entre {low} y {high}.")
    return number


def _decimal(form, name, label, *, places, low, high, allow_zero=True, no_dot_thousands=False):
    raw = _clean(form.get(name))
    if not raw:
        return None
    if no_dot_thousands and THOUSANDS_RE.fullmatch(raw):
        raise CatalogValidationError(
            f"{label}: parece un número con punto de miles. Escríbelo sin punto, por ejemplo 2500.")
    value = raw.replace(",", ".")
    try:
        number = Decimal(value)
    except InvalidOperation:
        raise CatalogValidationError(f"{label}: número no válido.") from None
    if not number.is_finite():
        raise CatalogValidationError(f"{label}: número no válido.")
    if number < low or number > high or (number == 0 and not allow_zero):
        raise CatalogValidationError(f"{label}: valor fuera del rango permitido.")
    quantum = Decimal(1).scaleb(-places)
    if number != number.quantize(quantum):
        hint = " Escribe el número sin punto de miles, por ejemplo 2500." if THOUSANDS_RE.fullmatch(value) else ""
        raise CatalogValidationError(f"{label}: máximo {places} decimales.{hint}")
    return number.quantize(quantum)


def _choice(form, name, label, allowed):
    value = _clean(form.get(name))
    if not value:
        return None
    if value not in allowed:
        raise CatalogValidationError(f"{label}: opción no válida.")
    return value


def _required_choice(form, name, label, allowed):
    value = _choice(form, name, label, allowed)
    if value is None:
        raise CatalogValidationError(f"{label}: es obligatorio.")
    return value


def parse_product_form(form, *, structural_locked, current, unit_dimensions, category_ids):
    """Devuelve (valores_producto, valores_perfil, perfil_tiene_datos).

    form: mapeo con .get (request.form).
    current: dict con los valores estructurales actuales (sku, product_kind, base_unit_id, tracks_batches).
    unit_dimensions: {id_unidad: dimension}.
    category_ids: ids de categorías activas.
    """
    c = _Collector()
    product: dict = {}

    if structural_locked:
        product.update({key: current[key] for key in STRUCTURAL})
    else:
        sku = _clean(form.get("sku")).upper()
        if not SKU_RE.fullmatch(sku):
            c.errors.append("SKU: usa 2 a 40 caracteres entre letras, números, punto, guion o guion bajo.")
        product["sku"] = sku
        product["product_kind"] = c.run(_required_choice, form, "product_kind", "Tipo de producto", KIND_LABELS)
        base_id = c.run(_integer, form, "base_unit_id", "Unidad base", low=1, high=2**62)
        if base_id is None or base_id not in unit_dimensions:
            c.errors.append("Unidad base: selecciona una unidad válida.")
        product["base_unit_id"] = base_id
        product["tracks_batches"] = "tracks_batches" in form

    product["name"] = c.run(_text, form, "name", "Nombre", maximum=200, required=True)
    product["description"] = c.run(_text, form, "description", "Descripción", maximum=5000)

    category_id = c.run(_integer, form, "category_id", "Categoría", low=1, high=2**62)
    if category_id is not None and category_id not in category_ids:
        c.errors.append("Categoría: selecciona una categoría activa.")
    product["category_id"] = category_id

    base_dimension = unit_dimensions.get(product.get("base_unit_id"))
    for field, label in (("purchase_unit_id", "Unidad de compra"), ("sales_unit_id", "Unidad de venta")):
        unit_id = c.run(_integer, form, field, label, low=1, high=2**62)
        if unit_id is not None:
            if unit_id not in unit_dimensions:
                c.errors.append(f"{label}: selecciona una unidad válida.")
            elif base_dimension and unit_dimensions[unit_id] != base_dimension:
                c.errors.append(f"{label}: debe medir lo mismo que la unidad base.")
        product[field] = unit_id

    for flag in ("is_sellable", "is_purchasable", "is_produced", "is_active"):
        product[flag] = flag in form
    if not (product["is_sellable"] or product["is_purchasable"] or product["is_produced"]):
        c.errors.append("Uso: marca al menos una opción entre vendible, comprable o producido.")
    if product.get("product_kind") == "SERVICE" and product.get("tracks_batches"):
        c.errors.append("Un servicio no puede manejar lotes.")

    product["costing_method"] = c.run(_choice, form, "costing_method", "Método de costeo", COSTING_LABELS) or "SYSTEM_DEFAULT"
    product["weight_kg"] = c.run(_decimal, form, "weight_kg", "Peso unitario (kg)", places=4, low=Decimal(0), high=BIG)
    product["min_stock"] = c.run(_decimal, form, "min_stock", "Existencia mínima", places=4, low=Decimal(0), high=BIG)
    product["barcode"] = c.run(_text, form, "barcode", "Código de barras", maximum=50)

    profile = {
        "variety": None,
        "process_method": c.run(_choice, form, "process_method", "Proceso", PROCESS_LABELS),
        "roast_level": c.run(_choice, form, "roast_level", "Tostión", ROAST_LABELS),
        "grind_type": c.run(_choice, form, "grind_type", "Molienda", GRIND_LABELS),
        "altitude_min_masl": c.run(_integer, form, "altitude_min_masl", "Altitud mínima", low=0, high=9000),
        "altitude_max_masl": c.run(_integer, form, "altitude_max_masl", "Altitud máxima", low=0, high=9000),
        "cupping_score": c.run(_decimal, form, "cupping_score", "Puntaje de taza", places=2, low=Decimal(0), high=Decimal(100)),
        "sensory_notes": c.run(_text, form, "sensory_notes", "Notas sensoriales", maximum=5000),
        "packaging_grams": c.run(_decimal, form, "packaging_grams", "Gramaje (g)", places=2,
                                 low=Decimal(0), high=Decimal("99999999"), allow_zero=False,
                                 no_dot_thousands=True),
    }
    variety = normalize_variety(form.get("variety"))
    if len(variety) > 80:
        c.errors.append("Variedad: máximo 80 caracteres.")
    profile["variety"] = variety or None
    low, high = profile["altitude_min_masl"], profile["altitude_max_masl"]
    if low is not None and high is not None and high < low:
        c.errors.append("Altitud: la máxima no puede ser menor que la mínima.")

    if c.errors:
        raise CatalogValidationError(c.errors)
    return product, profile, any(value is not None for value in profile.values())


def profile_gaps(product_kind, profile):
    """Datos que faltan para operar. Solo se exigen en productos terminados."""
    if product_kind != "FINISHED":
        return []
    profile = profile or {}
    gaps = []
    if not profile.get("variety"):
        gaps.append("variedad")
    if not profile.get("grind_type"):
        gaps.append("molienda")
    if not profile.get("packaging_grams"):
        gaps.append("gramaje")
    return gaps


def version_of(snapshot: dict) -> str:
    text = json.dumps(snapshot, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
