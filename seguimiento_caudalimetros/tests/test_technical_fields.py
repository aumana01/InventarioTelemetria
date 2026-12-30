from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import TestCase

from src.core import (
    NEW_TECHNICAL_FIELDS, PIPE_MATERIALS, TRANSDUCER_INSTALLATIONS,
    inventory_asset_number, asset_update_required, ASSET_UPDATE_WARNING,
    parse_optional_decimal, pipe_material_choices,
    review_prefill_values,
)
from src.dashboard import build_dashboard_tables
from src.supabase_repository import SupabaseReviewRepository


class FakeUI:
    def __init__(self):
        self.widgets = {}
        self.warnings = []

    def columns(self, n):
        return tuple(self for _ in range(n))

    def markdown(self, *_args, **_kwargs):
        pass

    def info(self, *_args, **_kwargs):
        pass

    def caption(self, *_args, **_kwargs):
        pass

    def warning(self, message):
        self.warnings.append(message)

    def error(self, message):
        self.warnings.append(message)

    def text_input(self, label, **kwargs):
        self.widgets[label] = kwargs
        return kwargs.get("value", "")

    def number_input(self, label, **kwargs):
        self.widgets[label] = kwargs
        return kwargs.get("value")

    def selectbox(self, label, **kwargs):
        self.widgets[label] = kwargs
        return kwargs["options"][kwargs["index"]]


def render_form(equipment_type, values, *, technical_ready=True,
                other_asset_ready=True, prefix="test", nis="1234"):
    path = Path(__file__).resolve().parents[1] / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                    and n.name == "render_equipment_generalities")
    ui = FakeUI()
    ns = dict(st=ui, Any=Any, PIPE_MATERIALS=PIPE_MATERIALS,
              TRANSDUCER_INSTALLATIONS=TRANSDUCER_INSTALLATIONS,
              NEW_TECHNICAL_FIELDS=NEW_TECHNICAL_FIELDS,
              inventory_asset_number=inventory_asset_number,
              asset_update_required=asset_update_required,
              ASSET_UPDATE_WARNING=ASSET_UPDATE_WARNING,
              pipe_material_choices=pipe_material_choices,
              parse_optional_decimal=parse_optional_decimal)
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(path), "exec"), ns)
    errors = []
    payload = ns["render_equipment_generalities"](
        prefix, equipment_type, values, inventory_snapshot={"NIS": nis, "ACTIVO": "OTRO"},
        technical_ready=technical_ready, other_asset_ready=other_asset_ready,
        field_errors=errors,
    )
    return payload, ui, errors


class TechnicalFieldsTests(TestCase):
    def test_dropdown_materials_and_existing_legacy_value(self):
        options, value = pipe_material_choices("pead")
        self.assertEqual(options, ["", *PIPE_MATERIALS])
        self.assertEqual(value, "PEAD")
        options, value = pipe_material_choices("Hierro dúctil")
        self.assertIn(value, options)

    def test_ultrasonic_fields_and_signed_delta(self):
        payload, ui, errors = render_form("Ultrasónico", {
            "pipe_material": "PVC", "circumference_mm": 1000.2,
            "wall_thickness_mm": 8.2, "transducer_distance_mm": 198.0,
            "transducer_installation": "Z", "transducer_model": "NIC-CO01020K",
            "ultrasonic_delta": "-1,07",
        })
        self.assertFalse(errors)
        self.assertEqual(payload["transducer_installation"], "Z")
        self.assertEqual(payload["transducer_model"], "NIC-CO01020K")
        self.assertEqual(payload["ultrasonic_delta"], -1.07)
        self.assertEqual(payload["pipe_material"], "PVC")
        self.assertIsNone(payload["calibration_factor"])
        self.assertTrue(ui.widgets["Activo (geodatabase)"]["disabled"])
        self.assertEqual(ui.widgets["Activo (geodatabase)"]["value"], "1234")
        self.assertNotIn("activo", payload)

    def test_distance_can_be_blank_or_zero_in_form(self):
        for distance in (None, 0, 120.5):
            payload, ui, errors = render_form("Ultrasónico", {
                "circumference_mm": 1000, "wall_thickness_mm": 8,
                "transducer_distance_mm": distance,
            })
            self.assertEqual(payload["transducer_distance_mm"], distance)
            self.assertIn("Distancia de transductores [mm] (opcional)", ui.widgets)
            self.assertFalse(errors)

    def test_electromagnetic_circumference_and_calibration(self):
        payload, ui, errors = render_form("Electromagnético", {
            "pipe_material": "Acero", "circumference_mm": 500,
            "calibration_factor": 1.025, "ultrasonic_delta": -1.07,
            "transducer_model": "NO APLICA", "transducer_installation": "V",
        })
        self.assertFalse(errors)
        self.assertEqual(payload["circumference_mm"], 500)
        self.assertEqual(payload["calibration_factor"], 1.025)
        self.assertIsNone(payload["wall_thickness_mm"])
        self.assertIsNone(payload["ultrasonic_delta"])
        self.assertIsNone(payload["transducer_installation"])
        self.assertNotIn("Delta", ui.widgets)

    def test_missing_migration_does_not_send_missing_columns(self):
        payload, ui, _ = render_form("Ultrasónico", {"pipe_material": "HD"},
                                       technical_ready=False)
        self.assertTrue(ui.warnings)
        self.assertTrue(set(NEW_TECHNICAL_FIELDS).isdisjoint(payload))
        self.assertEqual(payload["pipe_material"], "HD")

    def test_delta_validates_zero_comma_and_invalid(self):
        self.assertEqual(parse_optional_decimal("0"), 0)
        self.assertEqual(parse_optional_decimal("-1,07"), -1.07)
        self.assertIsNone(parse_optional_decimal(""))
        for value in ("nan", "inf", "abc"):
            with self.assertRaises(ValueError):
                parse_optional_decimal(value)
        payload, _, errors = render_form("Ultrasónico", {"ultrasonic_delta": "invalido"})
        self.assertTrue(errors)
        self.assertIsNone(payload["ultrasonic_delta"])

    def test_historical_values_and_asset_are_preserved(self):
        previous = review_prefill_values({
            "transducer_installation": "V", "transducer_model": "X",
            "ultrasonic_delta": 0,
        })
        self.assertEqual(previous["ultrasonic_delta"], 0)
        self.assertEqual(previous["transducer_model"], "X")
        self.assertEqual(inventory_asset_number({"NÚMERO_ACTIVO": "A001"}), "A001")
        self.assertEqual(inventory_asset_number({"NIS": "000123", "ACTIVO": "OTRO"}), "000123")
        self.assertEqual(inventory_asset_number({"nis": 123.0}), "123")
        self.assertEqual(inventory_asset_number({"NIS": None, "ACTIVO": "OTRO"}), "")

    def test_dashboard_technical_fields_respect_equipment_type(self):
        inventory = [{"ID equipo": "FM-1", "Equipo": "Prueba", "NIS": "001", "ACTIVO": "OTRO"}]
        reviews = [{"id": "r", "equipment_key": "FM-1", "equipment_type": "Electromagnético",
                    "reviewed_at": "2026-12-30T10:00:00Z", "pipe_material": "PVC",
                    "circumference_mm": 400, "calibration_factor": 1.1,
                    "ultrasonic_delta": -1.07, "transducer_model": "No aplica"}]
        summary, detail = build_dashboard_tables(inventory, reviews)
        self.assertEqual(summary.iloc[0]["Activo"], "001")
        self.assertEqual(summary.iloc[0]["Circunferencia (mm)"], 400)
        self.assertEqual(summary.iloc[0]["Factor de calibración"], 1.1)
        self.assertIsNone(summary.iloc[0]["Delta"])
        self.assertEqual(summary.iloc[0]["Modelo de transductores"], "")
        reviews[0]["geodatabase_snapshot"] = {"NIS": "ANTERIOR"}
        historical, _ = build_dashboard_tables(inventory, reviews, history=True)
        self.assertEqual(historical.iloc[0]["Activo"], "ANTERIOR")
        inventory[0]["NIS"] = None
        current, _ = build_dashboard_tables(inventory, reviews)
        self.assertEqual(current.iloc[0]["Activo"], "")

    def test_other_asset_is_recorded_with_warning_without_replacing_nis(self):
        payload, ui, errors = render_form("Electromagnético", {
            "other_asset_number": "000987"
        })
        self.assertEqual(payload["other_asset_number"], "000987")
        self.assertEqual(ui.widgets["Activo (geodatabase)"]["value"], "1234")
        self.assertTrue(ui.widgets["Activo (geodatabase)"]["disabled"])
        self.assertIn(ASSET_UPDATE_WARNING, ui.warnings)
        self.assertFalse(errors)

    def test_asset_difference_clears_only_for_new_revision_when_nis_matches(self):
        values = {"other_asset_number": "000987"}
        payload, ui, _ = render_form("Ultrasónico", values, prefix="new-FM", nis="000987")
        self.assertIsNone(payload["other_asset_number"])
        self.assertNotIn(ASSET_UPDATE_WARNING, ui.warnings)
        historical, _, _ = render_form("Ultrasónico", values, prefix="edit-R", nis="000987")
        self.assertEqual(historical["other_asset_number"], "000987")
        self.assertTrue(asset_update_required(None, "000987"))
        self.assertFalse(asset_update_required("000987", "000987"))

    def test_other_asset_old_schema_preserves_ordinary_saves(self):
        payload, ui, _ = render_form("Electromagnético", {"other_asset_number": "987"},
                                      other_asset_ready=False)
        self.assertNotIn("other_asset_number", payload)
        self.assertNotIn("Otro N.º de activo", ui.widgets)
        self.assertEqual(ui.widgets["Activo (geodatabase)"]["value"], "1234")

    def test_dashboard_reports_pending_until_current_nis_matches(self):
        inventory = [{"ID equipo": "FM-1", "Equipo": "Prueba", "NIS": "1234"}]
        reviews = [{"id": "r", "equipment_key": "FM-1", "equipment_type": "Ultrasónico",
                    "reviewed_at": "2026-12-30T10:00:00Z", "other_asset_number": "000987",
                    "geodatabase_snapshot": {"NIS": "1234"}}]
        summary, _ = build_dashboard_tables(inventory, reviews)
        self.assertEqual(summary.iloc[0]["Actualizar NIS"], "Pendiente")
        self.assertEqual(summary.iloc[0]["Otro N.º de activo"], "000987")
        inventory[0]["NIS"] = "000987"
        current, _ = build_dashboard_tables(inventory, reviews)
        self.assertEqual(current.iloc[0]["Actualizar NIS"], "Coincide")
        historical, _ = build_dashboard_tables(inventory, reviews, history=True)
        self.assertEqual(historical.iloc[0]["Actualizar NIS"], "Pendiente")

    def test_other_asset_schema_probe_independent_of_other_migration(self):
        class Query:
            def select(self, columns):
                assert columns == "other_asset_number"
                return self

            def limit(self, count):
                return self

            def execute(self):
                return SimpleNamespace(data=[])

        repo = object.__new__(SupabaseReviewRepository)
        repo.table_name = "caudalimetro_revisiones"
        repo.client = SimpleNamespace(table=lambda _: Query())
        self.assertTrue(repo.other_asset_schema_ready())

    def test_schema_probe_handles_old_schema_and_current_schema(self):
        class FakeMissing(Exception):
            code = "42703"

        class Query:
            def __init__(self, missing):
                self.missing = missing

            def select(self, columns):
                assert columns == ",".join(NEW_TECHNICAL_FIELDS)
                return self

            def limit(self, count):
                assert count == 1
                return self

            def execute(self):
                if self.missing:
                    raise FakeMissing("column does not exist")
                return SimpleNamespace(data=[])

        repo = object.__new__(SupabaseReviewRepository)
        repo.table_name = "caudalimetro_revisiones"
        for missing in (False, True):
            repo.client = SimpleNamespace(table=lambda _: Query(missing))
            self.assertEqual(repo.technical_schema_ready(), not missing)
