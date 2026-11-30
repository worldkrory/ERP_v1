import sys, unittest
from decimal import Decimal
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app" / "catalog"))
import product_fields as pf

UNITS = {1: "MASS", 2: "MASS", 3: "COUNT"}
CURRENT = {"sku": "DN-BR-5LB", "product_kind": "FINISHED", "base_unit_id": 3, "tracks_batches": True}


def parse(form, locked=False, current=CURRENT):
    return pf.parse_product_form(form, structural_locked=locked, current=current,
                                 unit_dimensions=UNITS, category_ids={10})


def base(**extra):
    form = {"sku": "dn-br-5lb-gr", "name": "Bourbon Rosado, 5LB, Grano", "product_kind": "FINISHED",
            "base_unit_id": "3", "is_sellable": "on", "is_produced": "on", "is_active": "on",
            "tracks_batches": "on"}
    form.update(extra)
    return form


class ParseTests(unittest.TestCase):
    def test_five_pound_product_profile(self):
        form = base(variety=" bourbón  rosado ", grind_type="GRANO", packaging_grams="2500")
        product, profile, has = parse(form)
        self.assertEqual(product["sku"], "DN-BR-5LB-GR")
        self.assertEqual(profile["variety"], "BOURBON ROSADO")
        self.assertEqual(profile["packaging_grams"], Decimal("2500.00"))
        self.assertTrue(has)

    def test_thousands_separator_is_rejected_with_hint(self):
        with self.assertRaises(pf.CatalogValidationError) as ctx:
            parse(base(packaging_grams="2.500"))
        self.assertIn("2500", " ".join(ctx.exception.messages))

    def test_comma_decimal_is_accepted(self):
        _, profile, _ = parse(base(packaging_grams="340,5"))
        self.assertEqual(profile["packaging_grams"], Decimal("340.50"))

    def test_zero_or_negative_grams_rejected(self):
        for value in ("0", "-5"):
            with self.assertRaises(pf.CatalogValidationError):
                parse(base(packaging_grams=value))

    def test_locked_structure_ignores_posted_values(self):
        form = base(sku="OTRO", product_kind="SUPPLY", base_unit_id="1")
        product, _, _ = parse(form, locked=True)
        self.assertEqual((product["sku"], product["product_kind"], product["base_unit_id"]),
                         ("DN-BR-5LB", "FINISHED", 3))
        self.assertTrue(product["tracks_batches"])

    def test_units_must_share_dimension(self):
        with self.assertRaises(pf.CatalogValidationError) as ctx:
            parse(base(purchase_unit_id="1"))
        self.assertIn("Unidad de compra", " ".join(ctx.exception.messages))

    def test_at_least_one_usage(self):
        form = base(); form.pop("is_sellable"); form.pop("is_produced")
        with self.assertRaises(pf.CatalogValidationError):
            parse(form)

    def test_service_cannot_track_batches(self):
        with self.assertRaises(pf.CatalogValidationError):
            parse(base(product_kind="SERVICE"))

    def test_altitude_order_and_score_range(self):
        with self.assertRaises(pf.CatalogValidationError) as ctx:
            parse(base(altitude_min_masl="2000", altitude_max_masl="1500", cupping_score="101"))
        self.assertEqual(len(ctx.exception.messages), 2)

    def test_multiple_errors_are_collected(self):
        with self.assertRaises(pf.CatalogValidationError) as ctx:
            parse({"sku": "!", "name": ""})
        self.assertGreaterEqual(len(ctx.exception.messages), 3)

    def test_unknown_category_rejected(self):
        with self.assertRaises(pf.CatalogValidationError):
            parse(base(category_id="99"))

    def test_empty_profile_has_no_data(self):
        _, profile, has = parse(base())
        self.assertFalse(has)
        self.assertTrue(all(v is None for v in profile.values()))

    def test_invalid_choice_rejected(self):
        with self.assertRaises(pf.CatalogValidationError):
            parse(base(grind_type="POLVO"))


class GapTests(unittest.TestCase):
    def test_finished_needs_three_fields(self):
        self.assertEqual(pf.profile_gaps("FINISHED", {}), ["variedad", "molienda", "gramaje"])
        full = {"variety": "CASTILLO", "grind_type": "GRANO", "packaging_grams": Decimal("340")}
        self.assertEqual(pf.profile_gaps("FINISHED", full), [])

    def test_other_kinds_have_no_gaps(self):
        self.assertEqual(pf.profile_gaps("SUPPLY", {}), [])
        self.assertEqual(pf.profile_gaps("RAW_MATERIAL", None), [])

    def test_version_changes_with_data(self):
        a = pf.version_of({"x": 1}); b = pf.version_of({"x": 2})
        self.assertNotEqual(a, b)
        self.assertEqual(a, pf.version_of({"x": 1}))


if __name__ == "__main__":
    unittest.main(verbosity=2)
