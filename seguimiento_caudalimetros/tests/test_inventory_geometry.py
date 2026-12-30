"""Regresión: la geometría solo filtra la representación cartográfica."""
import ast
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
from src.sql_repository import SqlMeterRepository


# Cargar las funciones de selección de app.py sin iniciar Streamlit ni conectar
# con servicios externos.
def helpers():
    path = Path(__file__).resolve().parents[1] / "app.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names = {"first_nonempty", "meter_name", "meter_system",
             "meter_has_valid_wgs84", "meter_is_usable"}
    functions = ast.Module(
        body=[n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names],
        type_ignores=[],
    )
    namespace = {"pd": pd}
    exec(compile(functions, str(path), "exec"), namespace)
    return namespace


def test_identified_meters_remain_in_inventory_without_geometry():
    h = helpers()
    rows = pd.DataFrame([
        {"Nombre": "Tanque Pozos", "LATITUD": None, "LONGITUD": None},
        {"Nombre": "Tanque Santa Ana (Pista)", "LATITUD": "inválida", "LONGITUD": -84.1},
        {"Nombre": "Otro equipo", "LATITUD": 9.9, "LONGITUD": -84.1},
        {"Nombre": None, "LATITUD": 9.9, "LONGITUD": -84.1},
    ])
    filtered = rows[rows.apply(h["meter_is_usable"], axis=1)]
    assert filtered["Nombre"].tolist() == [
        "Tanque Pozos", "Tanque Santa Ana (Pista)", "Otro equipo"
    ]
    mapped = filtered[filtered.apply(h["meter_has_valid_wgs84"], axis=1)]
    assert mapped["Nombre"].tolist() == ["Otro equipo"]


def test_sql_timeout_reports_network_context_without_claiming_connection():
    repo = SqlMeterRepository(SimpleNamespace())
    error = Exception("HYT00", "Login timeout expired")
    with patch.object(repo, "connect", side_effect=error):
        success, message = repo.ping()
    assert not success
    assert "HYT00" in message
    assert "red AyA" in message
