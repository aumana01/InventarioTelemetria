from __future__ import annotations

import re
from typing import TYPE_CHECKING, Iterable

import pandas as pd
from pyproj import Transformer

from .config import Settings

if TYPE_CHECKING:
    import pyodbc


# Los drivers de Microsoft comparten la sintaxis de conexión SQL Server.
# No se prueban drivers genéricos (p. ej. FreeTDS) automáticamente.
_SQL_DRIVER_PREFERENCE = (
    "ODBC Driver 18 for SQL Server",
    "ODBC Driver 17 for SQL Server",
    "ODBC Driver 13 for SQL Server",
    "ODBC Driver 11 for SQL Server",
)


def sql_driver_candidates(configured: str, installed: Iterable[str]) -> list[str]:
    """Respeta el driver configurado si existe; si no, usa uno Microsoft disponible."""
    by_name = {name.casefold(): name for name in installed}
    preferred = configured.strip().strip("{}").strip()
    requested = [] if preferred.casefold() in {"", "auto"} else [preferred]
    candidates = []
    for name in [*requested, *_SQL_DRIVER_PREFERENCE]:
        actual = by_name.get(name.casefold())
        if actual and actual not in candidates:
            candidates.append(actual)
    return candidates


def _missing_driver_error(installed: list[str]) -> RuntimeError:
    available = ", ".join(installed) or "ninguno"
    return RuntimeError(
        "No hay un controlador ODBC de SQL Server utilizable en este servidor "
        f"(controladores registrados: {available}). Instale Microsoft ODBC Driver "
        "18 o 17 para SQL Server en el equipo que ejecuta Python. "
        "En Streamlit Cloud, use app.data_source = 'supabase' y sincronice "
        "el inventario desde un equipo con acceso a la red AyA."
    )


def _driver_library_missing(exc: Exception) -> bool:
    # Solo se reintenta si no se pudo cargar el controlador; no si falla
    # la autenticación, el certificado o la conexión de red.
    message = str(exc).casefold()
    return (
        "can't open lib" in message
        or "data source name not found and no default driver specified" in message
    )


def _quote_identifier(value: str) -> str:
    if not value or not re.fullmatch(r"[A-Za-z0-9_]+", value):
        raise ValueError(f"Identificador SQL no permitido: {value!r}")
    return f"[{value}]"


def transform_crtm05_to_wgs84(meters: pd.DataFrame) -> pd.DataFrame:
    """Transforma X/Y CRTM05 (EPSG:5367) a LONGITUD/LATITUD WGS84 (EPSG:4326)."""
    if meters.empty:
        return meters.copy()
    required = {"X_CRTM05", "Y_CRTM05"}
    missing = required.difference(meters.columns)
    if missing:
        raise ValueError(f"Faltan columnas de coordenadas: {sorted(missing)}")
    result = meters.copy()
    result["LONGITUD"] = float("nan")
    result["LATITUD"] = float("nan")
    result["EPSG_WGS84"] = pd.Series(pd.NA, index=result.index, dtype="Int64")

    x = pd.to_numeric(result["X_CRTM05"], errors="coerce")
    y = pd.to_numeric(result["Y_CRTM05"], errors="coerce")
    valid_coordinates = x.notna() & y.notna()

    if valid_coordinates.any():
        transformer = Transformer.from_crs("EPSG:5367", "EPSG:4326", always_xy=True)
        lon, lat = transformer.transform(
            x.loc[valid_coordinates].astype(float).tolist(),
            y.loc[valid_coordinates].astype(float).tolist(),
        )
        result.loc[valid_coordinates, "LONGITUD"] = lon
        result.loc[valid_coordinates, "LATITUD"] = lat
        result.loc[valid_coordinates, "EPSG_WGS84"] = 4326

    return result


class SqlMeterRepository:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.last_source_name: str | None = None

    @staticmethod
    def _resolve_read_source(conn, schema: str, table: str) -> str:
        """Prefiere la vista versionada de ESRI cuando existe."""
        lower = table.lower()
        candidates = [table] if lower.endswith(("_evw", "_vw")) else [
            f"{table}_evw",
            f"{table}_vw",
        ]

        cursor = conn.cursor()
        for candidate in candidates:
            cursor.execute(
                """
                SELECT 1
                FROM INFORMATION_SCHEMA.VIEWS
                WHERE TABLE_SCHEMA = ?
                  AND TABLE_NAME = ?
                """,
                schema,
                candidate,
            )
            if cursor.fetchone():
                return candidate

        return table

    def driver_status(self) -> tuple[bool, str]:
        """Comprueba ODBC localmente sin intentar conectarse a la geodatabase."""
        try:
            import pyodbc
        except ImportError:
            return False, "pyodbc no está instalado en el entorno actual."

        try:
            installed = pyodbc.drivers()
        except Exception:
            return False, "No fue posible consultar los controladores ODBC del entorno."
        candidates = sql_driver_candidates(self.settings.sql_driver, installed)
        if not candidates:
            return False, str(_missing_driver_error(installed))
        return True, f"ODBC registrado: {candidates[0]}"

    def connect(self) -> "pyodbc.Connection":
        try:
            import pyodbc
        except ImportError as exc:
            raise RuntimeError("pyodbc no está instalado.") from exc

        s = self.settings
        if not s.sql_configured:
            raise RuntimeError("La conexión SQL no está configurada.")
        installed = pyodbc.drivers()
        candidates = sql_driver_candidates(s.sql_driver, installed)
        if not candidates:
            raise _missing_driver_error(installed)

        for driver in candidates:
            connection_string = (
                f"DRIVER={{{driver}}};"
                f"SERVER={s.sql_server};"
                f"DATABASE={s.sql_database};"
                f"UID={s.sql_username};"
                f"PWD={s.sql_password};"
                "Encrypt=yes;"
                "TrustServerCertificate=yes;"
                "Connection Timeout=15;"
            )
            try:
                return pyodbc.connect(connection_string)
            except pyodbc.Error as exc:
                if not _driver_library_missing(exc):
                    raise

        raise _missing_driver_error(installed)

    def load_meters(self) -> pd.DataFrame:
        schema = self.settings.sql_schema
        table = self.settings.sql_table
        schema_q = _quote_identifier(schema)

        with self.connect() as conn:
            source_name = self._resolve_read_source(conn, schema, table)
            self.last_source_name = source_name
            source_q = _quote_identifier(source_name)

            sql_fields = """
                SELECT COLUMN_NAME
                FROM INFORMATION_SCHEMA.COLUMNS
                WHERE TABLE_SCHEMA = ?
                  AND TABLE_NAME = ?
                  AND UPPER(COLUMN_NAME) <> 'SHAPE'
                ORDER BY ORDINAL_POSITION
            """
            fields = pd.read_sql_query(sql_fields, conn, params=[schema, source_name])
            if fields.empty:
                raise RuntimeError(
                    f"No se encontraron columnas para {schema}.{source_name}. "
                    "Verifique permisos y nombre."
                )

            field_names = fields["COLUMN_NAME"].astype(str).tolist()
            columns_sql = ",\n    ".join(
                "[" + name.replace("]", "]]") + "]" for name in field_names
            )
            query = f"""
                SELECT
                    {columns_sql},
                    SHAPE.STX AS X_CRTM05,
                    SHAPE.STY AS Y_CRTM05,
                    SHAPE.STSrid AS SRID_ORIGINAL
                FROM {schema_q}.{source_q}
            """
            meters = pd.read_sql_query(query, conn)

        return transform_crtm05_to_wgs84(meters)

    def ping(self) -> tuple[bool, str]:
        try:
            with self.connect() as conn:
                cursor = conn.cursor()
                cursor.execute("SELECT 1")
                cursor.fetchone()
            return True, "Conexión SQL correcta."
        except Exception as exc:
            state = str(exc.args[0]) if exc.args else ""
            if state in {"HYT00", "HYT01"}:
                return False, (
                    f"SQL ({state}): tiempo de espera agotado al conectar. "
                    "El controlador ODBC está disponible, pero no se completó "
                    "la conexión con el servidor. Compruebe acceso a la red AyA, "
                    "servidor/instancia, puerto y firewall desde el equipo que ejecuta Python. "
                    "Si la fuente activa es Supabase, compruebe el inventario por separado."
                )
            return False, f"SQL: {type(exc).__name__}: {exc}"
