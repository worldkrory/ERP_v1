"""Renderiza las plantillas con una base y un shell simulados (no necesita Flask)."""
import sys, unittest
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace as NS
from jinja2 import DictLoader, Environment, FileSystemLoader, ChoiceLoader

ROOT = Path(__file__).resolve().parents[1] / "app" / "catalog" / "templates"
STUBS = {
    "base.html": "<title>{% block title %}{% endblock %}</title>{% block head_extra %}{% endblock %}{% block content %}{% endblock %}",
    "admin/_admin_shell.html": "{% macro admin_shell(active_section='', active_module='', breadcrumb=[], page_kicker='', page_title='', page_hint='', page_actions='', admin_user=None) %}<main data-section='{{ active_section }}'>{% for c in breadcrumb %}<i>{{ c.label }}</i>{% endfor %}{{ caller() }}</main>{% endmacro %}",
}


def url_for(endpoint, **kw):
    suffix = "&".join(f"{k}={v}" for k, v in kw.items())
    return "/" + endpoint.replace(".", "/") + ("?" + suffix if suffix else "")


def env():
    e = Environment(loader=ChoiceLoader([DictLoader(STUBS), FileSystemLoader(str(ROOT))]), autoescape=True)
    e.globals.update(url_for=url_for, current_user=NS(email="a@b.c"))
    return e


KINDS = {"FINISHED": "Producto terminado", "SUPPLY": "Insumo o empaque"}
GRINDS = {"GRANO": "En grano", "MEDIO": "Molido medio"}
PRODUCT = NS(id=69, sku="DN-BR-LAV-5LB-GR", name="Bourbon Rosado, 5LB, Grano", product_kind="FINISHED", is_active=True)


def edit_context(**over):
    ctx = dict(product=PRODUCT,
        values=dict(sku="DN-BR-LAV-5LB-GR", name="Bourbon Rosado, 5LB, Grano", description="", product_kind="FINISHED",
                    category_id="", base_unit_id="3", purchase_unit_id="", sales_unit_id="", costing_method="SYSTEM_DEFAULT",
                    weight_kg="", min_stock="", barcode="", variety="BOURBON ROSADO", process_method="", roast_level="",
                    grind_type="GRANO", altitude_min_masl="", altitude_max_masl="", cupping_score="", sensory_notes="",
                    packaging_grams="2500.00"),
        flags=dict(is_sellable=True, is_purchasable=False, is_produced=True, is_active=True, tracks_batches=True),
        locked=True, unit_options=[(1, "KG"), (3, "UN")], category_options=[(10, "Café")], varieties=["CASTILLO"],
        kinds=KINDS, costing={"SYSTEM_DEFAULT": "Predeterminado del sistema"}, processes={"LAVADO": "Lavado"},
        roasts={"MEDIO": "Medio"}, grinds=GRINDS, csrf="tok", version="v1", errors=[], saved=False)
    ctx.update(over)
    return ctx


class RenderTests(unittest.TestCase):
    def test_list_renders_rows_and_gaps(self):
        rows = [
            {"p": NS(id=69, sku="DN-5LB", name="Bourbon 5LB", product_kind="FINISHED", is_active=True),
             "profile": {"variety": None, "grind_type": None, "packaging_grams": None}, "gaps": ["variedad", "molienda", "gramaje"]},
            {"p": NS(id=35, sku="DN-340", name="Bourbon 340", product_kind="FINISHED", is_active=False),
             "profile": {"variety": "BOURBON ROSADO", "grind_type": "GRANO", "packaging_grams": Decimal("340.00")}, "gaps": []},
            {"p": NS(id=2, sku="BOL", name="Bolsa", product_kind="SUPPLY", is_active=True),
             "profile": {"variety": None, "grind_type": None, "packaging_grams": None}, "gaps": []},
        ]
        html = env().get_template("catalog/products_list.html").render(
            rows=rows, q="", kind="", only_gaps=False, kinds=KINDS, grinds=GRINDS, gap_total=1, truncated=False)
        for text in ("Falta variedad, molienda, gramaje", "340 g", "Completo", "No aplica", "Inactivo", "3 productos",
                     "1 producto terminado con datos por completar", "/catalog/product_edit?product_id=69"):
            self.assertIn(text, html)

    def test_list_empty_state(self):
        html = env().get_template("catalog/products_list.html").render(
            rows=[], q="x", kind="", only_gaps=False, kinds=KINDS, grinds=GRINDS, gap_total=0, truncated=True)
        self.assertIn("No hay productos con esos filtros", html)
        self.assertIn("primeros 500", html)

    def test_edit_locked_disables_structure(self):
        html = env().get_template("catalog/product_edit.html").render(**edit_context())
        self.assertIn("ya tiene lotes o movimientos", html)
        self.assertIn('name="sku" value="DN-BR-LAV-5LB-GR" maxlength="40" disabled', html)
        self.assertIn('value="2500.00"', html)
        self.assertIn('<option value="3" selected>UN</option>', html)
        self.assertIn('<option value="GRANO" selected>En grano</option>', html)
        self.assertIn('name="csrf" value="tok"', html)

    def test_edit_unlocked_and_errors(self):
        html = env().get_template("catalog/product_edit.html").render(
            **edit_context(locked=False, errors=["Nombre: es obligatorio.", "SKU: no válido."], saved=True))
        self.assertNotIn("ya tiene lotes", html)
        self.assertIn("<li>Nombre: es obligatorio.</li>", html)
        self.assertIn("Cambios guardados", html)
        self.assertNotIn('maxlength="40" disabled', html)

    def test_escaping(self):
        ctx = edit_context()
        ctx["values"]["name"] = '"><script>alert(1)</script>'
        html = env().get_template("catalog/product_edit.html").render(**ctx)
        self.assertNotIn("<script>alert(1)</script>", html)


if __name__ == "__main__":
    unittest.main(verbosity=2)
