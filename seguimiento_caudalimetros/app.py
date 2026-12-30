from __future__ import annotations

import hmac
import html
import re
from datetime import date
from pathlib import Path
from typing import Any

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium

from src.config import Settings
from src.core import (
    AUTHORIZED_REVIEWERS,
    MEASUREMENT_MODES,
    MEASUREMENT_MODE_LABELS,
    QUALITY_VALUES,
    RECTIFICATION_VALUES,
    PIPE_MATERIALS,
    TRANSDUCER_INSTALLATIONS,
    NEW_TECHNICAL_FIELDS,
    inventory_asset_number,
    asset_update_required,
    ASSET_UPDATE_WARNING,
    pipe_material_choices,
    parse_optional_decimal,
    system_display_label,
    determine_key_column,
    determine_key_column_from_frame,
    infer_measurement_mode,
    maintenance_due_status,
    parse_measurement_coordinates,
    review_prefill_values,
    parse_sharepoint_attachment_url,
    snapshot_from_row,
    validate_html_file,
    validate_measurement_method,
    validate_review,
    validate_review_signature,
)
from src.graph_renderer import render_stored_graph
from src.dashboard import local_today, review_date as review_date_local
from src.dashboard_ui import render_dashboard
from src.sql_repository import SqlMeterRepository
from src.supabase_repository import SupabaseMeterRepository, SupabaseReviewRepository
from src.ui import load_css, readonly_snapshot, review_summary, status_badge

BASE_DIR = Path(__file__).resolve().parent

st.set_page_config(
    page_title="Seguimiento de Caudalímetros",
    page_icon="💧",
    layout="wide",
    initial_sidebar_state="expanded",
)
load_css(BASE_DIR / "assets" / "styles.css")

settings = Settings.load()


def password_gate() -> None:
    if not settings.app_password:
        return
    if st.session_state.get("authenticated"):
        return

    st.title("Seguimiento de Caudalímetros")
    st.caption("Acceso restringido")
    password = st.text_input("Contraseña de acceso", type="password")
    if st.button("Ingresar", type="primary"):
        if hmac.compare_digest(password, settings.app_password):
            st.session_state["authenticated"] = True
            st.rerun()
        st.error("Contraseña incorrecta.")
    st.stop()


password_gate()


def demo_meters() -> pd.DataFrame:
    return pd.DataFrame(
        [
            {
                "Código_Caudalimetro": "DEMO-001",
                "Nombre": "Caudalímetro demostración Guadalupe",
                "Sistema": "ME-A-02 Guadalupe",
                "Tipo": "Electromagnético",
                "Diámetro_mm": 250,
                "Estado": "Operativo",
                "LONGITUD": -84.0648,
                "LATITUD": 9.9524,
                "EPSG_WGS84": 4326,
            },
            {
                "Código_Caudalimetro": "DEMO-002",
                "Nombre": "Caudalímetro demostración La Valencia",
                "Sistema": "ME-A-17 La Valencia",
                "Tipo": "Ultrasónico",
                "Diámetro_mm": 400,
                "Estado": "Operativo",
                "LONGITUD": -84.1113,
                "LATITUD": 9.9711,
                "EPSG_WGS84": 4326,
            },
            {
                "Código_Caudalimetro": "DEMO-003",
                "Nombre": "Caudalímetro demostración Puente Mulas",
                "Sistema": "ME-A-19 Puente Mulas",
                "Tipo": "Electromagnético",
                "Diámetro_mm": 600,
                "Estado": "Revisión",
                "LONGITUD": -84.1440,
                "LATITUD": 9.9182,
                "EPSG_WGS84": 4326,
            },
        ]
    )


@st.cache_data(ttl=300, show_spinner=False)
def load_meters(current_settings: Settings) -> pd.DataFrame:
    if current_settings.demo_mode:
        return demo_meters()

    source = current_settings.meter_data_source
    if source == "supabase":
        if not current_settings.supabase_configured:
            raise RuntimeError(
                "La fuente de caudalímetros es Supabase, pero Supabase no está configurado."
            )
        return SupabaseMeterRepository(current_settings).load_meters()

    if source == "sql":
        if not current_settings.sql_configured:
            raise RuntimeError(
                "La fuente de caudalímetros es SQL, pero no hay credenciales SQL configuradas."
            )
        return SqlMeterRepository(current_settings).load_meters()

    raise RuntimeError(f"Fuente de datos no soportada: {source}")


@st.cache_resource
def get_supabase_meter_repo(current_settings: Settings) -> SupabaseMeterRepository:
    return SupabaseMeterRepository(current_settings)


@st.cache_resource
def get_supabase_repo(current_settings: Settings) -> SupabaseReviewRepository:
    return SupabaseReviewRepository(current_settings)


@st.cache_data(ttl=60, show_spinner=False)
def load_dashboard_reviews(current_settings: Settings) -> list[dict[str, Any]]:
    return get_supabase_repo(current_settings).list_dashboard_reviews()


@st.cache_data(ttl=60, show_spinner=False)
def load_equipment_control_defaults(
    current_settings: Settings,
    equipment_key: str,
) -> dict[str, str]:
    """Últimos tipo y números de serie guardados para un equipo específico."""
    return get_supabase_repo(current_settings).equipment_control_defaults(equipment_key)


@st.cache_data(ttl=30, show_spinner=False)
def load_technical_schema_ready(current_settings: Settings) -> bool:
    return get_supabase_repo(current_settings).technical_schema_ready()


def technical_schema_ready_for_form() -> bool:
    if settings.demo_mode or not settings.supabase_configured:
        return True
    try:
        return load_technical_schema_ready(settings)
    except Exception:
        st.warning("No fue posible comprobar las columnas técnicas nuevas en Supabase.")
        return False


@st.cache_data(ttl=30, show_spinner=False)
def load_other_asset_schema_ready(current_settings: Settings) -> bool:
    return get_supabase_repo(current_settings).other_asset_schema_ready()


def other_asset_schema_ready_for_form() -> bool:
    if settings.demo_mode or not settings.supabase_configured:
        return True
    try:
        return load_other_asset_schema_ready(settings)
    except Exception:
        st.warning("No fue posible comprobar la columna Otro N.º de activo en Supabase.")
        return False


@st.cache_data(ttl=30, show_spinner=False)
def load_latest_equipment_review(
    current_settings: Settings,
    equipment_key: str,
) -> dict[str, Any] | None:
    """Última ficha guardada para el identificador del caudalímetro seleccionado."""
    return get_supabase_repo(current_settings).latest_review(equipment_key)


def first_nonempty(row: pd.Series, candidates: list[str]) -> str:
    for column in candidates:
        if column in row.index:
            value = row.get(column)
            if pd.notna(value) and str(value).strip():
                return str(value).strip()
    return ""


def normalized_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def find_column(columns: list[str], candidates: list[str]) -> str | None:
    by_normalized = {normalized_header(column): column for column in columns}
    for candidate in candidates:
        found = by_normalized.get(normalized_header(candidate))
        if found:
            return found
    return None


def meter_system(row: pd.Series, system_column: str | None = None) -> str:
    if system_column and system_column in row.index:
        value = row.get(system_column)
        if pd.notna(value) and str(value).strip():
            return str(value).strip()
    return first_nonempty(
        row,
        [
            "OBSERVACIO",
            "OBSERVACION",
            "Observacio",
            "Observacion",
            "Sistema_De_Abastecimiento",
            "SISTEMA_DE_ABASTECIMIENTO",
            "Sistema de Abastecimiento",
            "Código_Sistema",
            "Codigo_Sistema",
            "CODIGO_SISTEMA",
            "Sistema",
            "SISTEMA",
            "NOMBRE_SISTEMA",
            "Nombre_Sistema",
        ],
    )


def meter_name(row: pd.Series, name_column: str | None = None) -> str:
    if name_column and name_column in row.index:
        value = row.get(name_column)
        if pd.notna(value) and str(value).strip():
            return str(value).strip()
    return first_nonempty(
        row,
        [
            "DESCRIPCIO",
            "DESCRIPCION",
            "Descripcion",
            "Descripción",
            "Nombre_Caudalimetro",
            "NOMBRE_CAUDALIMETRO",
            "Nombre del Caudalímetro",
            "Nombre_Equipo",
            "NOMBRE_EQUIPO",
            "Nombre",
            "NOMBRE",
            "DESCRIPCION",
            "Descripción",
            "Descripcion",
            "UBICACION",
            "Ubicación",
        ],
    )


def meter_label(
    row: pd.Series,
    key_column: str,
    system_column: str | None = None,
    name_column: str | None = None,
) -> str:
    system = meter_system(row, system_column)
    name = meter_name(row, name_column)
    parts = [value for value in [system, name] if value]
    if parts:
        return " — ".join(parts)
    return f"Caudalímetro (ID interno {row.get(key_column, '')})"


def search_normalized(value: str) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value).lower())


def meter_has_valid_wgs84(row: pd.Series) -> bool:
    try:
        latitude = float(row.get("LATITUD"))
        longitude = float(row.get("LONGITUD"))
    except (TypeError, ValueError):
        return False
    if pd.isna(latitude) or pd.isna(longitude):
        return False
    return -90 <= latitude <= 90 and -180 <= longitude <= 180


def meter_is_usable(
    row: pd.Series,
    system_column: str | None = None,
    name_column: str | None = None,
) -> bool:
    """El inventario operativo no depende de la geometría del activo."""
    return bool(
        meter_system(row, system_column)
        or meter_name(row, name_column)
    )


def meter_matches_search(
    row: pd.Series,
    query: str,
    system_column: str | None,
    name_column: str | None,
) -> bool:
    query = str(query or "").strip()
    if not query:
        return True
    system = meter_system(row, system_column)
    name = meter_name(row, name_column)
    plain_query = query.lower()
    combined = f"{system} {system_display_label(system)} {name}".lower()
    if plain_query in combined:
        return True
    compact_query = search_normalized(query)
    compact_combined = search_normalized(combined)
    return bool(compact_query and compact_query in compact_combined)


ESRI_WORLD_IMAGERY = (
    "https://server.arcgisonline.com/ArcGIS/rest/services/"
    "World_Imagery/MapServer/tile/{z}/{y}/{x}"
)


def render_satellite_point_map(
    latitude: float,
    longitude: float,
    label: str,
    height: int = 500,
    zoom: int = 18,
) -> None:
    safe_label = html.escape(str(label or "Punto de medición"))

    fmap = folium.Map(
        location=[float(latitude), float(longitude)],
        zoom_start=zoom,
        tiles=None,
        control_scale=True,
        prefer_canvas=True,
    )

    folium.TileLayer(
        tiles=ESRI_WORLD_IMAGERY,
        attr="Esri, Maxar, Earthstar Geographics, and the GIS User Community",
        name="Esri World Imagery",
        overlay=False,
        control=False,
        max_zoom=20,
    ).add_to(fmap)

    folium.CircleMarker(
        location=[float(latitude), float(longitude)],
        radius=7,
        color="#FFFFFF",
        weight=3,
        fill=True,
        fill_color="#007AFF",
        fill_opacity=1.0,
        tooltip=folium.Tooltip(
            safe_label,
            permanent=True,
            sticky=False,
            direction="top",
            offset=(0, -5),
            style=(
                "background-color: rgba(20,28,38,0.92);"
                "color: #ffffff;"
                "font-size: 12px;"
                "font-weight: 700;"
                "line-height: 1.15;"
                "padding: 4px 8px;"
                "border: 1px solid rgba(255,255,255,0.92);"
                "border-radius: 6px;"
                "box-shadow: 0 2px 6px rgba(0,0,0,0.35);"
                "white-space: nowrap;"
            ),
        ),
    ).add_to(fmap)

    st_folium(
        fmap,
        width=None,
        height=height,
        use_container_width=True,
        returned_objects=[],
        key=f"sat-map-{float(latitude):.6f}-{float(longitude):.6f}-{safe_label}",
    )


def render_meter_map(row: pd.Series, height: int = 500) -> None:
    lat = row.get("LATITUD")
    lon = row.get("LONGITUD")
    if not meter_has_valid_wgs84(row):
        st.warning("Este equipo está en el inventario, pero no tiene coordenadas WGS84 válidas. Su ficha sigue disponible.")
        return

    label = meter_name(row) or "Caudalímetro"
    render_satellite_point_map(
        latitude=float(lat),
        longitude=float(lon),
        label=label,
        height=height,
        zoom=18,
    )
    st.caption(
        f"{label} · WGS84: {float(lat):.6f}, {float(lon):.6f} · "
        "Fondo satelital: Esri World Imagery"
    )


def render_review_equipment_map(
    selected_row: pd.Series,
    inventory: pd.DataFrame,
    *,
    key_column: str,
    system_column: str | None = None,
    name_column: str | None = None,
    height: int = 500,
) -> str | None:
    """Mapa de revisión: equipo activo destacado y caudalímetros vecinos atenuados."""
    selected_lat = selected_row.get("LATITUD")
    selected_lon = selected_row.get("LONGITUD")
    if not meter_has_valid_wgs84(selected_row):
        st.warning("Este equipo está en el inventario, pero no tiene coordenadas WGS84 válidas. Puede revisar su ficha y registrar un punto de medición si dispone de coordenadas verificadas.")
        return None

    selected_lat = float(selected_lat)
    selected_lon = float(selected_lon)
    selected_key = str(selected_row.get(key_column, ""))
    selected_label = meter_label(
        selected_row,
        key_column,
        system_column,
        name_column,
    )

    fmap = folium.Map(
        location=[selected_lat, selected_lon],
        zoom_start=18,
        tiles=None,
        control_scale=True,
        prefer_canvas=True,
    )

    folium.TileLayer(
        tiles=ESRI_WORLD_IMAGERY,
        attr="Esri, Maxar, Earthstar Geographics, and the GIS User Community",
        name="Esri World Imagery",
        overlay=False,
        control=False,
        max_zoom=20,
    ).add_to(fmap)

    # Cuando varios equipos están muy próximos, las etiquetas permanentes
    # se distribuyen alrededor de los puntos para reducir traslapes visuales.
    label_slots = [
        ("top", (0, -8)),
        ("right", (8, 0)),
        ("bottom", (0, 8)),
        ("left", (-8, 0)),
        ("top", (78, -24)),
        ("top", (-78, -24)),
        ("bottom", (78, 24)),
        ("bottom", (-78, 24)),
    ]
    placed_reference_points: list[tuple[float, float]] = []

    for _, meter in inventory.iterrows():
        meter_lat = meter.get("LATITUD")
        meter_lon = meter.get("LONGITUD")
        if not meter_has_valid_wgs84(meter):
            continue

        meter_key = str(meter.get(key_column, ""))
        if meter_key == selected_key:
            continue

        meter_lat_f = float(meter_lat)
        meter_lon_f = float(meter_lon)
        nearby_count = sum(
            1
            for placed_lat, placed_lon in placed_reference_points
            if abs(meter_lat_f - placed_lat) <= 0.00035
            and abs(meter_lon_f - placed_lon) <= 0.00035
        )
        label_direction, label_offset = label_slots[
            nearby_count % len(label_slots)
        ]
        placed_reference_points.append((meter_lat_f, meter_lon_f))

        reference_label = meter_name(meter, name_column)
        if not reference_label:
            reference_label = str(meter.get(key_column, "Caudalímetro"))
        folium.CircleMarker(
            location=[meter_lat_f, meter_lon_f],
            radius=5,
            color="#F59E0B",
            weight=1.5,
            opacity=0.82,
            fill=True,
            fill_color="#F59E0B",
            fill_opacity=0.58,
            tooltip=folium.Tooltip(
                html.escape(reference_label),
                permanent=True,
                sticky=False,
                direction=label_direction,
                offset=label_offset,
                style=(
                    "background-color: rgba(255,248,235,0.88);"
                    "color: #7c4a03;"
                    "font-size: 9px;"
                    "font-weight: 600;"
                    "line-height: 1.10;"
                    "padding: 1px 5px;"
                    "border: 1px solid rgba(245,158,11,0.65);"
                    "border-radius: 5px;"
                    "box-shadow: 0 1px 3px rgba(0,0,0,0.18);"
                    "white-space: normal;"
                    "max-width: 165px;"
                    "text-align: left;"
                    "opacity: 0.92;"
                ),
            ),
        ).add_to(fmap)

    folium.CircleMarker(
        location=[selected_lat, selected_lon],
        radius=8,
        color="#FFFFFF",
        weight=3,
        opacity=1.0,
        fill=True,
        fill_color="#007AFF",
        fill_opacity=1.0,
        tooltip=folium.Tooltip(
            html.escape(selected_label),
            permanent=True,
            sticky=False,
            direction="top",
            offset=(0, -5),
            style=(
                "background-color: rgba(20,28,38,0.92);"
                "color: #ffffff;"
                "font-size: 12px;"
                "font-weight: 700;"
                "line-height: 1.15;"
                "padding: 4px 8px;"
                "border: 1px solid rgba(255,255,255,0.92);"
                "border-radius: 6px;"
                "box-shadow: 0 2px 6px rgba(0,0,0,0.35);"
                "white-space: nowrap;"
            ),
        ),
    ).add_to(fmap)

    map_state = st_folium(
        fmap,
        width=None,
        height=height,
        use_container_width=True,
        returned_objects=["last_object_clicked"],
        key=f"review-map-{selected_key}-{selected_lat:.6f}-{selected_lon:.6f}",
    )
    st.caption(
        f"{selected_label} · WGS84: {selected_lat:.6f}, {selected_lon:.6f} · "
        "Azul: equipo activo · Ámbar: otros caudalímetros. "
        "Las etiquetas cercanas se distribuyen automáticamente para mejorar la lectura. "
        "Haga clic en otro punto para cambiar de equipo."
    )

    clicked = (
        map_state.get("last_object_clicked")
        if isinstance(map_state, dict)
        else None
    )
    if not isinstance(clicked, dict):
        return None

    clicked_lat = clicked.get("lat")
    clicked_lon = clicked.get("lng")
    if clicked_lon is None:
        clicked_lon = clicked.get("lon")
    try:
        clicked_lat = float(clicked_lat)
        clicked_lon = float(clicked_lon)
    except (TypeError, ValueError):
        return None

    nearest_key: str | None = None
    nearest_distance: float | None = None
    for _, meter in inventory.iterrows():
        meter_lat = meter.get("LATITUD")
        meter_lon = meter.get("LONGITUD")
        if not meter_has_valid_wgs84(meter):
            continue
        distance = (
            (float(meter_lat) - clicked_lat) ** 2
            + (float(meter_lon) - clicked_lon) ** 2
        )
        if nearest_distance is None or distance < nearest_distance:
            nearest_distance = distance
            nearest_key = str(meter.get(key_column, ""))

    return nearest_key


def render_measurement_point_map(
    latitude: float,
    longitude: float,
    label: str = "Punto de medición",
) -> None:
    render_satellite_point_map(
        latitude=float(latitude),
        longitude=float(longitude),
        label=label,
        height=320,
        zoom=18,
    )
    st.caption(
        f"{label} · WGS84: {float(latitude):.6f}, {float(longitude):.6f} · "
        "Fondo satelital: Esri World Imagery"
    )


def get_review_repo() -> SupabaseReviewRepository | None:
    if not settings.supabase_configured:
        return None
    return get_supabase_repo(settings)


def _review_date_value(value: Any) -> date | None:
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def _quality_index(value: Any) -> int:
    try:
        return list(QUALITY_VALUES).index(str(value))
    except ValueError:
        return 1


def _rectification_index(value: Any) -> int:
    try:
        return list(RECTIFICATION_VALUES).index(str(value))
    except ValueError:
        return 0


def _yes_no_choice(value: Any) -> str:
    if value is True:
        return "Sí"
    if value is False:
        return "No"
    return "Sin verificar"


def _yes_no_value(choice: str) -> bool | None:
    if choice == "Sí":
        return True
    if choice == "No":
        return False
    return None


def _yes_no_index(value: Any) -> int:
    return ["Sin verificar", "Sí", "No"].index(_yes_no_choice(value))


def _maintenance_badge(
    value: Any,
    months: int,
    *,
    applicable: bool = True,
    condition_ok: bool = True,
) -> None:
    kind, message = maintenance_due_status(
        value,
        months,
        applicable=applicable,
        condition_ok=condition_ok,
    )
    status_badge(message, kind)


def render_maintenance_section(
    prefix: str,
    current: dict[str, Any] | None = None,
    equipment_type: str = "No definido",
) -> dict[str, Any]:
    current = current or {}
    st.markdown("### ASPECTOS DE MANTENIMIENTO")
    st.caption(
        "El semáforo se calcula automáticamente con la fecha registrada. "
        "Verde = vigente; rojo = vencido, sin fecha o condición no satisfactoria."
    )

    gel_applicable = st.checkbox(
        "Aplica cambio de gel",
        value=bool(
            current.get("maintenance_gel_applicable")
            if current.get("maintenance_gel_applicable") is not None
            else True
        ),
        key=f"{prefix}-maintenance-gel-applicable",
    )
    c1, c2 = st.columns([0.72, 0.28])
    gel_date = c1.date_input(
        "Cambio de gel",
        value=_review_date_value(current.get("maintenance_gel_date")),
        max_value=date.today(),
        disabled=not gel_applicable,
        key=f"{prefix}-maintenance-gel",
    )
    with c2:
        st.caption("Vigencia: 6 meses")
        _maintenance_badge(gel_date, 6, applicable=gel_applicable)

    alignment_applicable = st.checkbox(
        "Aplica alineación y sujeción de transductores",
        value=bool(
            current.get("maintenance_transducers_alignment_applicable")
            if current.get("maintenance_transducers_alignment_applicable") is not None
            else True
        ),
        key=f"{prefix}-maintenance-alignment-applicable",
    )
    c1, c2 = st.columns([0.72, 0.28])
    alignment_date = c1.date_input(
        "Transductores alineados y con buena sujeción",
        value=_review_date_value(
            current.get("maintenance_transducers_alignment_date")
        ),
        max_value=date.today(),
        disabled=not alignment_applicable,
        key=f"{prefix}-maintenance-alignment",
    )
    with c2:
        st.caption("Vigencia: 6 meses")
        _maintenance_badge(
            alignment_date,
            6,
            applicable=alignment_applicable,
        )

    download_applicable = st.checkbox(
        "Aplica descarga de datos internos del equipo",
        value=bool(
            current.get("maintenance_internal_download_applicable")
            if current.get("maintenance_internal_download_applicable") is not None
            else True
        ),
        key=f"{prefix}-maintenance-download-applicable",
        help="Desmarque para equipos antiguos donde esta función no aplica.",
    )
    c1, c2 = st.columns([0.72, 0.28])
    internal_download_date = c1.date_input(
        "Última descarga de datos internos",
        value=_review_date_value(
            current.get("maintenance_internal_download_date")
        ),
        max_value=date.today(),
        disabled=not download_applicable,
        key=f"{prefix}-maintenance-download",
    )
    with c2:
        st.caption("Vigencia: 6 meses")
        _maintenance_badge(
            internal_download_date,
            6,
            applicable=download_applicable,
        )

    c1, c2 = st.columns([0.72, 0.28])
    simultaneous_date = c1.date_input(
        "Última instalación simultánea con otro equipo",
        value=_review_date_value(
            current.get("maintenance_simultaneous_installation_date")
        ),
        max_value=date.today(),
        key=f"{prefix}-maintenance-simultaneous",
    )
    with c2:
        st.caption("Vigencia: 12 meses")
        _maintenance_badge(simultaneous_date, 12)

    insertion_cleaning_date = None
    if equipment_type == "Inserción":
        c1, c2 = st.columns([0.72, 0.28])
        insertion_cleaning_date = c1.date_input(
            "Limpieza del sensor de inserción",
            value=_review_date_value(
                current.get("maintenance_insertion_sensor_cleaning_date")
            ),
            max_value=date.today(),
            key=f"{prefix}-maintenance-insertion-cleaning",
        )
        with c2:
            st.caption("Vigencia: 12 meses")
            _maintenance_badge(insertion_cleaning_date, 12)

    solar_applicable = st.checkbox(
        "Aplica limpieza de panel solar y gabinete",
        value=bool(
            current.get("maintenance_solar_panel_applicable")
            if current.get("maintenance_solar_panel_applicable") is not None
            else False
        ),
        key=f"{prefix}-maintenance-solar-applicable",
    )
    c1, c2 = st.columns([0.72, 0.28])
    solar_cleaning_date = c1.date_input(
        "Limpieza de panel solar y gabinete",
        value=_review_date_value(
            current.get("maintenance_solar_panel_cleaning_date")
        ),
        max_value=date.today(),
        disabled=not solar_applicable,
        key=f"{prefix}-maintenance-solar-cleaning",
    )
    with c2:
        st.caption("Vigencia: 12 meses")
        _maintenance_badge(
            solar_cleaning_date,
            12,
            applicable=solar_applicable,
        )

    st.markdown("**Funcionamiento en SCADA**")
    s1, s2, s3 = st.columns([0.34, 0.38, 0.28])
    scada_choice = s1.selectbox(
        "¿Funciona en SCADA?",
        options=["Sin verificar", "Sí", "No"],
        index=_yes_no_index(current.get("maintenance_scada_working")),
        key=f"{prefix}-maintenance-scada-working",
    )
    scada_date = s2.date_input(
        "Fecha de verificación SCADA",
        value=_review_date_value(current.get("maintenance_scada_check_date")),
        max_value=date.today(),
        key=f"{prefix}-maintenance-scada-date",
    )
    with s3:
        st.caption("Vigencia: 1 mes")
        _maintenance_badge(
            scada_date,
            1,
            condition_ok=(scada_choice == "Sí"),
        )

    return {
        "maintenance_gel_applicable": bool(gel_applicable),
        "maintenance_gel_date": (
            gel_date.isoformat() if gel_applicable and gel_date else None
        ),
        "maintenance_transducers_alignment_applicable": bool(
            alignment_applicable
        ),
        "maintenance_transducers_alignment_date": (
            alignment_date.isoformat()
            if alignment_applicable and alignment_date
            else None
        ),
        "maintenance_internal_download_applicable": bool(download_applicable),
        "maintenance_internal_download_date": (
            internal_download_date.isoformat()
            if download_applicable and internal_download_date
            else None
        ),
        "maintenance_simultaneous_installation_date": (
            simultaneous_date.isoformat() if simultaneous_date else None
        ),
        "maintenance_insertion_sensor_cleaning_date": (
            insertion_cleaning_date.isoformat()
            if equipment_type == "Inserción" and insertion_cleaning_date
            else None
        ),
        "maintenance_solar_panel_applicable": bool(solar_applicable),
        "maintenance_solar_panel_cleaning_date": (
            solar_cleaning_date.isoformat()
            if solar_applicable and solar_cleaning_date
            else None
        ),
        "maintenance_scada_working": _yes_no_value(scada_choice),
        "maintenance_scada_check_date": (
            scada_date.isoformat() if scada_date else None
        ),
    }


def render_repairs_section(
    prefix: str,
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    # Una revisión nueva inicia con todos los aspectos pendientes; al editar
    # una revisión anterior se respetan sus valores realmente guardados.
    is_new_review = current is None
    current = current or {}
    st.markdown("### ASPECTOS DE REPARACIÓN O MANTENIMIENTO")
    if is_new_review:
        st.caption(
            "Sin revisión previa: todos los aspectos inician pendientes (rojo). "
            "Desmarque los que haya verificado como sin pendiente."
        )
    else:
        st.caption(
            "Estados recuperados de la revisión anterior: verde = sin pendiente, "
            "rojo = pendiente. Compruebe cada estado y actualice lo que corresponda."
        )

    fields = [
        ("repair_signal_pending", "Señal"),
        ("repair_calibration_pending", "Calibración"),
        ("repair_power_pending", "Energía"),
        ("repair_wiring_pending", "Cableado"),
        ("repair_software_firmware_pending", "Actualización de Software / Firmware"),
        ("repair_perspective_pending", "Visualización en Perspective"),
        ("repair_vision_cco_pending", "Visualización en Vision Client de CCO (PC)"),
        (
            "repair_vision_scada_vr2_pending",
            "Visualización en Vision Client de SCADA vr2 (PC)",
        ),
        (
            "repair_vision_reports_pending",
            "Descarga de datos en módulo de reportes de Vision Client",
        ),
        ("repair_temporary_replacement", "Sustitución total temporal del equipo"),
        ("repair_permanent_replacement", "Sustitución total permanente del equipo"),
    ]

    payload: dict[str, Any] = {}
    for key, label in fields:
        r1, r2 = st.columns([0.72, 0.28])
        pending = r1.checkbox(
            f"{label}: existe pendiente / falla",
            value=bool(current.get(key, is_new_review)),
            key=f"{prefix}-{key}",
        )
        with r2:
            status_badge(
                "🔴 Pendiente" if pending else "🟢 Sin pendiente",
                "error" if pending else "success",
            )
        payload[key] = bool(pending)

    p1, p2 = st.columns([0.72, 0.28])
    spare_required = p1.checkbox(
        "Requiere un repuesto particular",
        value=bool(current.get("repair_spare_part_required", is_new_review)),
        key=f"{prefix}-repair-spare-part",
    )
    with p2:
        status_badge(
            "🔴 Requiere repuesto" if spare_required else "🟢 Sin pendiente",
            "error" if spare_required else "success",
        )
    spare_detail = ""
    if spare_required:
        spare_detail = st.text_input(
            "Indique cuál repuesto requiere",
            value=str(current.get("repair_spare_part_detail") or ""),
            key=f"{prefix}-repair-spare-detail",
        )

    payload["repair_spare_part_required"] = bool(spare_required)
    payload["repair_spare_part_detail"] = spare_detail.strip() or None
    return payload


def render_control_general_equipment(
    prefix: str,
    current: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = current or {}

    current_type = str(current.get("equipment_type") or "No definido")
    if current_type == "No definido" and current.get("is_ultrasonic"):
        current_type = "Ultrasónico"

    choices = [
        "Seleccione tipo de equipo",
        "Ultrasónico",
        "Electromagnético",
        "Inserción",
        "Canal Abierto",
    ]
    current_choice = (
        current_type if current_type in choices[1:] else choices[0]
    )
    equipment_type_choice = st.selectbox(
        "Tipo de equipo",
        options=choices,
        index=choices.index(current_choice),
        key=f"{prefix}-control-equipment-type",
    )
    equipment_type = (
        "No definido"
        if equipment_type_choice == "Seleccione tipo de equipo"
        else equipment_type_choice
    )

    equipment_serial = st.text_input(
        "Número de serie del equipo",
        value=str(current.get("equipment_serial") or ""),
        placeholder="Ej.: 2531NF62664",
        key=f"{prefix}-equipment-serial",
    )

    transducer_serial = None
    if equipment_type == "Ultrasónico":
        transducer_serial = (
            st.text_input(
                "Número de serie de transductores",
                value=str(current.get("transducer_serial") or ""),
                placeholder="Ej.: 2527CO13328",
                key=f"{prefix}-transducer-serial-control",
            ).strip()
            or None
        )
    else:
        st.caption(
            "Número de serie de transductores: no aplica para el tipo de equipo seleccionado."
        )

    return {
        "equipment_type": equipment_type,
        "equipment_serial": equipment_serial.strip() or None,
        "transducer_serial": transducer_serial,
    }


def render_equipment_generalities(
    prefix: str,
    equipment_type: str,
    current: dict[str, Any] | None = None,
    *,
    inventory_snapshot: dict[str, Any] | None = None,
    technical_ready: bool = True,
    other_asset_ready: bool = True,
    field_errors: list[str] | None = None,
) -> dict[str, Any]:
    current = current or {}
    st.markdown("### GENERALIDADES DEL EQUIPO")
    nis = inventory_asset_number(inventory_snapshot)
    st.text_input(
        "Activo (geodatabase)",
        value=nis or "Sin activo registrado",
        disabled=True,
        key=f"{prefix}-inventory-asset",
    )

    payload: dict[str, Any] = {
        "is_ultrasonic": equipment_type == "Ultrasónico",
        "pipe_material": None,
        "circumference_mm": None,
        "wall_thickness_mm": None,
        "transducer_distance_mm": None,
        "electromagnetic_diameter": None,
        "calibration_factor": None,
        "open_channel_height": None,
        "open_channel_width": None,
        "open_channel_x_downstream": None,
        "open_channel_y_downstream": None,
        "open_channel_surface_type": None,
        "insertion_depth": None,
        "insertion_diameter": None,
    }

    if other_asset_ready:
        previous_other = str(current.get("other_asset_number") or "").strip()
        # En una revisión nueva, dejar de precargar una discrepancia ya resuelta
        # por la sincronización del NIS. Las fichas históricas se conservan.
        if prefix.startswith("new-") and not asset_update_required(nis, previous_other):
            previous_other = ""
        other = st.text_input(
            "Otro N.º de activo",
            value=previous_other,
            placeholder="Ingrese el N.º de activo encontrado si es diferente al NIS",
            help=ASSET_UPDATE_WARNING,
            key=f"{prefix}-other-asset-number",
        ).strip()
        payload["other_asset_number"] = other or None
        if asset_update_required(nis, other):
            st.warning(ASSET_UPDATE_WARNING)
    else:
        st.caption(
            "Otro N.º de activo requiere ejecutar migration_20261230_other_asset.sql en Supabase."
        )

    if technical_ready:
        payload.update({field: None for field in NEW_TECHNICAL_FIELDS})
    elif equipment_type == "Ultrasónico":
        st.warning(
            "Instalación V/Z, modelo de transductores y Delta requieren ejecutar "
            "migration_20261230_technical_fields.sql en Supabase. "
            "Los demás campos pueden seguir guardándose."
        )

    if equipment_type != "No definido":
        material_options, saved_material = pipe_material_choices(current.get("pipe_material"))
        payload["pipe_material"] = st.selectbox(
            "Material de la tubería",
            options=material_options,
            index=material_options.index(saved_material),
            format_func=lambda value: (
                "Sin registrar" if not value else value if value in PIPE_MATERIALS
                else f"{value} (valor histórico)"
            ),
            key=f"{prefix}-pipe-material-select",
        ) or None

    if equipment_type == "Ultrasónico":
        u1, u2, u3 = st.columns(3)
        circumference = u1.number_input(
            "Circunferencia [mm]",
            min_value=0.0,
            value=float(current.get("circumference_mm") or 0),
            step=0.1,
            format="%.2f",
            key=f"{prefix}-circumference",
        )
        thickness = u2.number_input(
            "Espesor de pared [mm]",
            min_value=0.0,
            value=float(current.get("wall_thickness_mm") or 0),
            step=0.1,
            format="%.2f",
            key=f"{prefix}-wall-thickness",
        )
        distance = u3.number_input(
            "Distancia de transductores [mm] (opcional)",
            min_value=0.0,
            value=(float(current["transducer_distance_mm"])
                   if current.get("transducer_distance_mm") is not None else None),
            placeholder="Sin dato o 0",
            help="Puede dejarse vacía o registrar 0 si no se conoce la distancia.",
            step=0.1,
            format="%.2f",
            key=f"{prefix}-transducer-distance",
        )
        payload["circumference_mm"] = circumference
        payload["wall_thickness_mm"] = thickness
        payload["transducer_distance_mm"] = distance
        if technical_ready:
            install_options = ["", *TRANSDUCER_INSTALLATIONS]
            installation = str(current.get("transducer_installation") or "").upper()
            t1, t2 = st.columns(2)
            payload["transducer_installation"] = t1.selectbox(
                "Instalado en", options=install_options,
                index=install_options.index(installation) if installation in install_options else 0,
                format_func=lambda value: value or "Sin registrar",
                key=f"{prefix}-transducer-installation",
            ) or None
            payload["transducer_model"] = t2.text_input(
                "Modelo de transductores",
                value=str(current.get("transducer_model") or ""),
                placeholder="Ej.: NIC-CO01020K",
                key=f"{prefix}-transducer-model",
            ).strip() or None
            delta_value = current.get("ultrasonic_delta")
            delta_text = st.text_input(
                "Delta",
                value="" if delta_value is None else str(delta_value).replace(".", ","),
                placeholder="Ej.: -1,07",
                help="Admite valores negativos y separador decimal de coma o punto.",
                key=f"{prefix}-ultrasonic-delta",
            )
            try:
                payload["ultrasonic_delta"] = parse_optional_decimal(delta_text)
            except ValueError as exc:
                if field_errors is not None:
                    field_errors.append(f"Delta: {exc}")
                st.error(f"Delta: {exc}")

    elif equipment_type == "Electromagnético":
        e1, e2, e3 = st.columns(3)
        existing_circumference = current.get("circumference_mm")
        payload["circumference_mm"] = e3.number_input(
            "Circunferencia [mm]",
            min_value=0.0,
            value=float(existing_circumference) if existing_circumference is not None else None,
            step=0.1,
            format="%.2f",
            key=f"{prefix}-electromagnetic-circumference",
        )
        diameter = e1.number_input(
            "Diámetro",
            min_value=0.0,
            value=float(current.get("electromagnetic_diameter") or 0),
            step=0.1,
            key=f"{prefix}-electromagnetic-diameter",
        )
        calibration = e2.number_input(
            "Factor de calibración",
            min_value=0.0,
            value=(float(current["calibration_factor"])
                   if current.get("calibration_factor") is not None else None),
            step=0.0001,
            format="%.4f",
            key=f"{prefix}-calibration-factor",
        )
        payload["electromagnetic_diameter"] = diameter or None
        payload["calibration_factor"] = calibration

    elif equipment_type == "Canal Abierto":
        c1, c2 = st.columns(2)
        payload["open_channel_height"] = c1.number_input(
            "Altura de canal",
            min_value=0.0,
            value=float(current.get("open_channel_height") or 0),
            step=0.01,
            key=f"{prefix}-channel-height",
        )
        payload["open_channel_width"] = c2.number_input(
            "Ancho de canal",
            min_value=0.0,
            value=float(current.get("open_channel_width") or 0),
            step=0.01,
            key=f"{prefix}-channel-width",
        )
        c3, c4 = st.columns(2)
        payload["open_channel_x_downstream"] = c3.number_input(
            "X del equipo en sentido aguas abajo",
            value=float(current.get("open_channel_x_downstream") or 0),
            step=0.01,
            key=f"{prefix}-channel-x",
        )
        payload["open_channel_y_downstream"] = c4.number_input(
            "Y del equipo en sentido aguas abajo",
            value=float(current.get("open_channel_y_downstream") or 0),
            step=0.01,
            key=f"{prefix}-channel-y",
        )
        payload["open_channel_surface_type"] = (
            st.text_input(
                "Tipo de superficie",
                value=str(current.get("open_channel_surface_type") or ""),
                key=f"{prefix}-channel-surface",
            ).strip()
            or None
        )

    elif equipment_type == "Inserción":
        i1, i2 = st.columns(2)
        depth = i1.number_input(
            "Profundidad de inserción",
            min_value=0.0,
            value=float(current.get("insertion_depth") or 0),
            step=0.1,
            key=f"{prefix}-insertion-depth",
        )
        diameter = i2.number_input(
            "Diámetro",
            min_value=0.0,
            value=float(current.get("insertion_diameter") or 0),
            step=0.1,
            key=f"{prefix}-insertion-diameter",
        )
        payload["insertion_depth"] = depth or None
        payload["insertion_diameter"] = diameter or None

    elif equipment_type == "No definido":
        st.info("Seleccione el tipo de equipo en Control general de la revisión.")

    return payload


def render_review_maintenance_status(review: dict[str, Any]) -> None:
    st.markdown("### Estado de mantenimiento")
    equipment_type = str(review.get("equipment_type") or "No definido")
    maintenance_rows = [
        (
            "Cambio de gel",
            "maintenance_gel_date",
            6,
            bool(review.get("maintenance_gel_applicable", True)),
            True,
        ),
        (
            "Alineación y sujeción de transductores",
            "maintenance_transducers_alignment_date",
            6,
            bool(
                review.get("maintenance_transducers_alignment_applicable", True)
            ),
            True,
        ),
        (
            "Descarga de datos internos",
            "maintenance_internal_download_date",
            6,
            bool(review.get("maintenance_internal_download_applicable", True)),
            True,
        ),
        (
            "Instalación simultánea con otro equipo",
            "maintenance_simultaneous_installation_date",
            12,
            True,
            True,
        ),
        (
            "Limpieza del sensor de inserción",
            "maintenance_insertion_sensor_cleaning_date",
            12,
            equipment_type == "Inserción",
            True,
        ),
        (
            "Limpieza de panel solar y gabinete",
            "maintenance_solar_panel_cleaning_date",
            12,
            bool(review.get("maintenance_solar_panel_applicable", False)),
            True,
        ),
        (
            "Funcionamiento en SCADA",
            "maintenance_scada_check_date",
            1,
            True,
            review.get("maintenance_scada_working") is True,
        ),
    ]
    for label, key, months, applies, condition_ok in maintenance_rows:
        m1, m2 = st.columns([0.62, 0.38])
        value = review.get(key)
        m1.write(f"**{label}:** {value or 'Sin fecha'}")
        with m2:
            _maintenance_badge(
                value,
                months,
                applicable=applies,
                condition_ok=condition_ok,
            )


def render_review_repairs_status(review: dict[str, Any]) -> None:
    st.markdown("### Aspectos de reparación o mantenimiento")
    repair_rows = [
        ("Señal", "repair_signal_pending"),
        ("Calibración", "repair_calibration_pending"),
        ("Energía", "repair_power_pending"),
        ("Cableado", "repair_wiring_pending"),
        ("Actualización de Software / Firmware", "repair_software_firmware_pending"),
        ("Visualización en Perspective", "repair_perspective_pending"),
        ("Vision Client CCO", "repair_vision_cco_pending"),
        ("Vision Client SCADA vr2", "repair_vision_scada_vr2_pending"),
        ("Descarga módulo de reportes", "repair_vision_reports_pending"),
        ("Sustitución temporal", "repair_temporary_replacement"),
        ("Sustitución permanente", "repair_permanent_replacement"),
    ]
    for label, key in repair_rows:
        pending = bool(review.get(key, False))
        r1, r2 = st.columns([0.72, 0.28])
        r1.write(label)
        with r2:
            status_badge(
                "🔴 Pendiente" if pending else "🟢 Sin pendiente",
                "error" if pending else "success",
            )

    spare = bool(review.get("repair_spare_part_required", False))
    r1, r2 = st.columns([0.72, 0.28])
    detail = str(review.get("repair_spare_part_detail") or "").strip()
    r1.write("Repuesto particular" + (f": {detail}" if spare and detail else ""))
    with r2:
        status_badge(
            "🔴 Requiere repuesto" if spare else "🟢 Sin pendiente",
            "error" if spare else "success",
        )


def render_review_generalities(review: dict[str, Any]) -> None:
    st.markdown("### Generalidades del equipo")
    equipment_type = str(review.get("equipment_type") or "No definido")
    general_rows = [
        ("Tipo de equipo", equipment_type),
        ("Activo (geodatabase)", inventory_asset_number(review.get("geodatabase_snapshot")) or None),
        ("Otro N.º de activo", review.get("other_asset_number")),
        ("Número de serie del equipo", review.get("equipment_serial")),
        ("Material de la tubería", review.get("pipe_material")),
    ]
    if equipment_type == "Ultrasónico" or review.get("is_ultrasonic"):
        general_rows.extend(
            [
                ("Modelo de transductores", review.get("transducer_model")),
                ("Número de serie de transductores", review.get("transducer_serial")),
                ("Circunferencia [mm]", review.get("circumference_mm")),
                ("Espesor de pared [mm]", review.get("wall_thickness_mm")),
                ("Instalado en", review.get("transducer_installation")),
                ("Delta", review.get("ultrasonic_delta")),
                (
                    "Distancia de transductores [mm]",
                    review.get("transducer_distance_mm"),
                ),
            ]
        )
    elif equipment_type == "Electromagnético":
        general_rows.extend(
            [
                ("Diámetro", review.get("electromagnetic_diameter")),
                ("Circunferencia [mm]", review.get("circumference_mm")),
                ("Factor de calibración", review.get("calibration_factor")),
            ]
        )
    elif equipment_type == "Canal Abierto":
        general_rows.extend(
            [
                ("Altura de canal", review.get("open_channel_height")),
                ("Ancho de canal", review.get("open_channel_width")),
                ("X aguas abajo", review.get("open_channel_x_downstream")),
                ("Y aguas abajo", review.get("open_channel_y_downstream")),
                ("Tipo de superficie", review.get("open_channel_surface_type")),
            ]
        )
    elif equipment_type == "Inserción":
        general_rows.extend(
            [
                ("Profundidad de inserción", review.get("insertion_depth")),
                ("Diámetro", review.get("insertion_diameter")),
            ]
        )

    if asset_update_required(
        inventory_asset_number(review.get("geodatabase_snapshot")),
        review.get("other_asset_number"),
    ):
        st.warning("Discrepancia registrada en esta revisión: " + ASSET_UPDATE_WARNING)

    st.dataframe(
        pd.DataFrame(general_rows, columns=["Campo", "Valor"]),
        hide_index=True,
        width="stretch",
    )


def render_review_control_sections(review: dict[str, Any]) -> None:
    render_review_maintenance_status(review)
    render_review_repairs_status(review)
    render_review_generalities(review)


@st.dialog("Editar revisión")
def edit_review_dialog(
    review: dict[str, Any],
    review_repo: SupabaseReviewRepository,
) -> None:
    review_id = str(review.get("id") or "")
    old_storage_path = str(review.get("graph_storage_path") or "").strip() or None
    old_graph_source = str(review.get("graph_source") or "none")
    old_graph_format = str(review.get("graph_format") or "html")
    old_sharepoint_url = str(review.get("graph_original_url") or "").strip()

    st.caption(
        "Los atributos históricos de la geodatabase se mantienen sin cambios. "
        "Aquí puede corregir la información registrada en la revisión."
    )

    st.markdown("### CONTROL GENERAL DE LA REVISIÓN")
    control_fields = render_control_general_equipment(
        f"edit-{review_id}",
        review,
    )

    notes = st.text_area(
        "Observaciones adicionales",
        value=str(review.get("notes") or ""),
        height=90,
        key=f"edit-notes-{review_id}",
    )

    maintenance_fields = render_maintenance_section(
        f"edit-{review_id}",
        review,
        equipment_type=control_fields["equipment_type"],
    )
    repair_fields = render_repairs_section(
        f"edit-{review_id}",
        review,
    )
    technical_errors: list[str] = []
    equipment_fields = render_equipment_generalities(
        f"edit-{review_id}",
        control_fields["equipment_type"],
        review,
        inventory_snapshot=review.get("geodatabase_snapshot"),
        technical_ready=technical_schema_ready_for_form(),
        other_asset_ready=other_asset_schema_ready_for_form(),
        field_errors=technical_errors,
    )

    st.markdown("### MEDICIÓN PUNTUAL COMPARATIVA")
    previous_mode = infer_measurement_mode(review)
    measurement_mode = st.radio(
        "¿Cómo se documentó la medición?",
        options=list(MEASUREMENT_MODES),
        index=(list(MEASUREMENT_MODES).index(previous_mode)
               if previous_mode in MEASUREMENT_MODES else None),
        format_func=lambda mode: MEASUREMENT_MODE_LABELS[mode],
        key=f"edit-measurement-mode-{review_id}",
        horizontal=True,
    )

    point_flow_lps = None
    point_observations = ""
    register_measurement_point = False
    measurement_latitude_text = ""
    measurement_longitude_text = ""
    measurement_location_notes = ""
    rectification_status = "No se ha realizado"
    rectification_equipment = ""
    measurement_quality = None
    last_maintenance_date = None
    selected_graph_source = "none"
    replacement_html = None
    sharepoint_url = ""

    if measurement_mode == "puntual":
        st.markdown("#### Medición puntual de caudal")
        point_flow_lps = st.number_input(
            "Caudal medido (L/s)",
            min_value=0.0,
            value=(float(review["point_flow_lps"])
                   if review.get("point_flow_lps") is not None else None),
            step=0.1,
            format="%.3f",
            placeholder="Ingrese el caudal registrado en L/s",
            key=f"edit-point-flow-{review_id}",
        )
        point_observations = st.text_area(
            "Observaciones de la medición puntual",
            value=str(review.get("point_observations") or ""),
            key=f"edit-point-observations-{review_id}",
        )

        st.markdown("#### Ubicación (opcional)")
        has_measurement_point = (
            review.get("measurement_latitude") is not None
            and review.get("measurement_longitude") is not None
        )
        register_measurement_point = st.checkbox(
            "Registrar ubicación de la medición, distinta o complementaria al macromedidor",
            value=has_measurement_point,
            key=f"edit-point-enabled-{review_id}",
        )
        if register_measurement_point:
            m1, m2 = st.columns(2)
            measurement_latitude_text = m1.text_input(
                "Latitud WGS84",
                value=("" if review.get("measurement_latitude") is None
                       else str(review.get("measurement_latitude"))),
                key=f"edit-lat-{review_id}",
            )
            measurement_longitude_text = m2.text_input(
                "Longitud WGS84",
                value=("" if review.get("measurement_longitude") is None
                       else str(review.get("measurement_longitude"))),
                key=f"edit-lon-{review_id}",
            )
            measurement_location_notes = st.text_input(
                "Referencia del punto",
                value=str(review.get("measurement_location_notes") or ""),
                key=f"edit-point-notes-{review_id}",
            )

    elif measurement_mode == "temporal":
        st.markdown("#### Medición temporal con gráfico")
        rectification_status = st.radio(
            "¿El equipo se ha logrado rectificar con otro equipo de forma simultánea?",
            options=list(RECTIFICATION_VALUES),
            index=_rectification_index(review.get("rectification_status")),
            key=f"edit-rectification-{review_id}",
        )
        if rectification_status == "Sí, con medición simultánea":
            rectification_equipment = st.text_input(
                "Equipo utilizado para rectificar",
                value=str(review.get("rectification_equipment") or ""),
                key=f"edit-rectification-equipment-{review_id}",
            )
            measurement_quality = st.selectbox(
                "Calidad de medición",
                options=list(QUALITY_VALUES),
                index=_quality_index(review.get("measurement_quality")),
                key=f"edit-quality-{review_id}",
            )
            last_maintenance_date = st.date_input(
                "Fecha del último mantenimiento / medición",
                value=_review_date_value(review.get("last_maintenance_date")),
                max_value=local_today(),
                key=f"edit-maintenance-{review_id}",
            )

        st.markdown("#### Gráfico comparativo")
        graph_labels = {
            "manual": "Archivo HTML",
            "sharepoint_link": "Vínculo MS List / SharePoint",
        }
        graph_values = list(graph_labels)
        normalized_source = (
            "sharepoint_link" if old_graph_source == "sharepoint" else old_graph_source
        )
        selected_graph_source = st.selectbox(
            "Origen del gráfico",
            options=graph_values,
            index=(graph_values.index(normalized_source)
                   if normalized_source in graph_values else 0),
            format_func=lambda value: graph_labels[value],
            key=f"edit-graph-source-{review_id}",
        )

        if selected_graph_source == "sharepoint_link":
            sharepoint_url = st.text_input(
                "Hipervínculo SharePoint",
                value=old_sharepoint_url,
                key=f"edit-sharepoint-url-{review_id}",
            )
            if sharepoint_url.strip():
                parsed_link = parse_sharepoint_attachment_url(sharepoint_url)
                if parsed_link and parsed_link.get("item_id"):
                    st.caption(
                        f"ID detectado: {parsed_link['item_id']} · "
                        f"{parsed_link.get('file_name') or 'archivo no identificado'}"
                    )
        elif selected_graph_source == "manual":
            replacement_html = st.file_uploader(
                "Reemplazar HTML (opcional)",
                type=["html", "htm"],
                key=f"edit-html-{review_id}",
                help="Si ya existe un HTML manual, se conserva si no carga otro.",
            )
    else:
        # Un registro antiguo sin modalidad sigue siendo editable sin perder datos.
        st.info(
            "Esta revisión histórica no tiene modalidad registrada. Puede elegir "
            "una de las dos opciones o conservarla sin cambiar estos datos."
        )
        rectification_status = (
            str(review.get("rectification_status") or "No se ha realizado")
        )
        rectification_equipment = str(review.get("rectification_equipment") or "")
        measurement_quality = review.get("measurement_quality")
        last_maintenance_date = _review_date_value(review.get("last_maintenance_date"))
        point_flow_lps = review.get("point_flow_lps")
        point_observations = str(review.get("point_observations") or "")
        selected_graph_source = old_graph_source

    st.markdown("### FIRMA Y CIERRE DE LA REVISIÓN")
    old_reviewer = str(review.get("reviewed_by") or "").strip()
    if old_reviewer and old_reviewer not in AUTHORIZED_REVIEWERS:
        st.info(
            f"Responsable histórico: {old_reviewer}. "
            "Seleccione una persona autorizada para guardar cambios."
        )
    reviewed_by = st.selectbox(
        "Responsable de la revisión (firma)",
        options=("", *AUTHORIZED_REVIEWERS),
        index=(
            AUTHORIZED_REVIEWERS.index(old_reviewer) + 1
            if old_reviewer in AUTHORIZED_REVIEWERS else 0
        ),
        format_func=lambda value: value or "Seleccione una persona autorizada",
        key=f"edit-reviewed-by-{review_id}",
    )
    signed_review_date = st.date_input(
        "Fecha de la revisión del equipo",
        value=(_review_date_value(review.get("review_date"))
               or review_date_local(review.get("reviewed_at"))
               or local_today()),
        max_value=local_today(),
        key=f"edit-review-date-{review_id}",
    )

    if st.button(
        "Guardar cambios",
        type="primary",
        use_container_width=True,
        key=f"save-edit-review-{review_id}",
    ):
        validation_data = {
            "rectification_status": rectification_status,
            "rectification_equipment": rectification_equipment,
            "is_ultrasonic": equipment_fields["is_ultrasonic"],
            "circumference_mm": equipment_fields["circumference_mm"],
            "wall_thickness_mm": equipment_fields["wall_thickness_mm"],
            "transducer_distance_mm": equipment_fields["transducer_distance_mm"],
            "measurement_quality": measurement_quality,
        }
        errors = list(validate_review(validation_data).errors)
        errors.extend(technical_errors)
        errors.extend(
            validate_review_signature(
                reviewed_by, signed_review_date, today=local_today()
            ).errors
        )
        if control_fields.get("equipment_type") == "No definido":
            errors.append("Seleccione el tipo de equipo.")
        if (
            repair_fields.get("repair_spare_part_required")
            and not repair_fields.get("repair_spare_part_detail")
        ):
            errors.append("Indique cuál repuesto particular requiere el equipo.")

        measurement_latitude = None
        measurement_longitude = None
        if register_measurement_point:
            (
                measurement_latitude,
                measurement_longitude,
                coordinate_validation,
            ) = parse_measurement_coordinates(
                measurement_latitude_text,
                measurement_longitude_text,
            )
            errors.extend(coordinate_validation.errors)

        new_storage_path = old_storage_path
        graph_format = old_graph_format
        graph_original_url = (
            old_sharepoint_url if measurement_mode is None else None
        )
        sharepoint_item_id = (
            review.get("sharepoint_item_id") if measurement_mode is None else None
        )
        sharepoint_file_name = (
            review.get("sharepoint_file_name") if measurement_mode is None else None
        )
        storage_path_to_cleanup = None

        if selected_graph_source == "none":
            if old_storage_path:
                storage_path_to_cleanup = old_storage_path
            new_storage_path = None
            graph_format = "html"

        elif selected_graph_source == "sharepoint_link":
            parsed_link = parse_sharepoint_attachment_url(sharepoint_url)
            if not sharepoint_url.strip():
                errors.append("Ingrese el vínculo SharePoint del gráfico.")
            elif parsed_link is None:
                errors.append(
                    "El vínculo debe ser HTTPS y pertenecer a un dominio *.sharepoint.com."
                )
            else:
                graph_original_url = sharepoint_url.strip()
                sharepoint_item_id = parsed_link.get("item_id")
                sharepoint_file_name = parsed_link.get("file_name")
                if (
                    old_graph_source not in {"sharepoint", "sharepoint_link"}
                    or graph_original_url != old_sharepoint_url
                ):
                    if old_storage_path:
                        storage_path_to_cleanup = old_storage_path
                    new_storage_path = None
                    graph_format = "html"

        elif selected_graph_source == "manual":
            if replacement_html is not None:
                html_validation = validate_html_file(
                    replacement_html.name,
                    replacement_html.getvalue(),
                )
                errors.extend(html_validation.errors)
            elif old_graph_source != "manual" or not old_storage_path:
                errors.append(
                    "Seleccione un archivo HTML para cambiar el origen del gráfico a manual."
                )

        errors.extend(
            validate_measurement_method(
                measurement_mode, point_flow_lps, selected_graph_source,
                allow_legacy_none=True,
            ).errors
        )
        if errors:
            for error in errors:
                st.error(error)
            return

        try:
            if selected_graph_source == "manual" and replacement_html is not None:
                uploaded_path = review_repo.upload_html(
                    equipment_key=str(review.get("equipment_key") or ""),
                    filename=replacement_html.name,
                    content=replacement_html.getvalue(),
                )
                if old_storage_path and old_storage_path != uploaded_path:
                    storage_path_to_cleanup = old_storage_path
                new_storage_path = uploaded_path
                graph_format = "html"
                sharepoint_file_name = replacement_html.name

            payload = {
                "rectification_status": rectification_status,
                "rectification_equipment": rectification_equipment.strip() or None,
                "measurement_quality": measurement_quality,
                "last_maintenance_date": (
                    last_maintenance_date.isoformat()
                    if last_maintenance_date
                    else None
                ),
                "notes": notes.strip() or None,
                "reviewed_by": reviewed_by or None,
                "review_date": signed_review_date.isoformat(),
                "measurement_method": measurement_mode,
                "point_flow_lps": (
                    float(point_flow_lps)
                    if measurement_mode == "puntual" and point_flow_lps is not None
                    else (review.get("point_flow_lps") if measurement_mode is None else None)
                ),
                "point_observations": (
                    point_observations.strip() or None
                    if measurement_mode in ("puntual", None) else None
                ),
                "measurement_latitude": (
                    measurement_latitude if register_measurement_point
                    else (review.get("measurement_latitude")
                          if measurement_mode is None else None)
                ),
                "measurement_longitude": (
                    measurement_longitude if register_measurement_point
                    else (review.get("measurement_longitude")
                          if measurement_mode is None else None)
                ),
                "measurement_location_notes": (
                    measurement_location_notes.strip() or None
                    if register_measurement_point
                    else (review.get("measurement_location_notes")
                          if measurement_mode is None else None)
                ),
                "graph_source": selected_graph_source,
                "graph_format": graph_format,
                "graph_storage_path": new_storage_path,
                "graph_original_url": graph_original_url,
                "sharepoint_item_id": sharepoint_item_id,
                "sharepoint_file_name": sharepoint_file_name,
            }
            payload.update(control_fields)
            payload.update(equipment_fields)
            payload.update(maintenance_fields)
            payload.update(repair_fields)

            review_repo.update_review(review_id, payload)
            load_dashboard_reviews.clear()
            load_equipment_control_defaults.clear()
            load_latest_equipment_review.clear()

            if storage_path_to_cleanup and storage_path_to_cleanup != new_storage_path:
                try:
                    review_repo.delete_html(storage_path_to_cleanup)
                except Exception:
                    pass

            st.session_state["review_action_message"] = "Revisión actualizada correctamente."
            st.rerun()
        except Exception as exc:
            st.error(f"No fue posible actualizar la revisión: {exc}")
            if "caudalimetro_ultrasonic_values_chk" in str(exc):
                st.info("Si la distancia de transductores está vacía o en cero, ejecute migration_20261230_optional_transducer_distance.sql en Supabase.")


@st.dialog("Eliminar revisión")
def delete_review_dialog(
    review: dict[str, Any],
    review_repo: SupabaseReviewRepository,
) -> None:
    review_id = str(review.get("id") or "")
    st.warning(
        "Esta acción elimina definitivamente este registro del historial. "
        "No modifica la geodatabase del caudalímetro."
    )
    st.write(
        f"**Registro:** {review.get('reviewed_at') or 'Sin fecha'} · "
        f"{review.get('measurement_quality') or 'Sin calidad'}"
    )
    confirm = st.checkbox(
        "Confirmo que deseo eliminar esta revisión.",
        key=f"confirm-delete-review-{review_id}",
    )
    if st.button(
        "Eliminar definitivamente",
        type="primary",
        use_container_width=True,
        disabled=not confirm,
        key=f"delete-review-{review_id}",
    ):
        try:
            result = review_repo.delete_review(
                review_id=review_id,
                graph_storage_path=review.get("graph_storage_path"),
            )
            load_dashboard_reviews.clear()
            load_equipment_control_defaults.clear()
            load_latest_equipment_review.clear()
            message = "Revisión eliminada correctamente."
            if result.get("storage_warning"):
                message += " " + str(result["storage_warning"])
            st.session_state["review_action_message"] = message
            st.rerun()
        except Exception as exc:
            st.error(f"No fue posible eliminar la revisión: {exc}")


@st.dialog("Cambiar de caudalímetro")
def confirm_equipment_change_dialog(
    current_index: int,
    target_index: int,
    meters: pd.DataFrame,
    key_column: str,
    system_column: str | None,
    name_column: str | None,
) -> None:
    current_label = meter_label(
        meters.loc[current_index],
        key_column,
        system_column,
        name_column,
    )
    target_label = meter_label(
        meters.loc[target_index],
        key_column,
        system_column,
        name_column,
    )

    st.warning(
        "Si ha ingresado información en el formulario de revisión y todavía "
        "no la ha guardado, esos cambios se perderán al cambiar de caudalímetro."
    )
    st.markdown(f"**Equipo actual:** {current_label}")
    st.markdown(f"**Cambiar a:** {target_label}")

    cancel_col, confirm_col = st.columns(2)
    with cancel_col:
        if st.button(
            "Cancelar",
            use_container_width=True,
            key="cancel-equipment-change",
        ):
            st.session_state["_selector_sync_index"] = current_index
            st.session_state.pop("_pending_equipment_change_index", None)
            st.rerun()

    with confirm_col:
        if st.button(
            "Cambiar equipo",
            type="primary",
            use_container_width=True,
            key="confirm-equipment-change",
        ):
            st.session_state["_active_review_equipment_index"] = target_index
            # El selector se sincroniza al inicio del siguiente render para no
            # modificar una clave de widget ya instanciada en el diálogo.
            st.session_state["_selector_sync_index"] = target_index
            st.session_state.pop("_pending_equipment_change_index", None)
            st.session_state.pop("_last_map_clicked_equipment_key", None)
            st.rerun()


@st.dialog("Gráfico comparativo de mediciones", width="large")
def large_graph_dialog(
    graph_content: bytes,
    graph_format: str,
    graph_key: str,
    equipment_label: str,
) -> None:
    if equipment_label:
        st.caption(equipment_label)
    render_stored_graph(
        graph_content,
        graph_format=graph_format,
        key=f"large-{graph_key}",
        height=780,
    )


def render_graph_for_review(
    review: dict[str, Any],
    review_repo: SupabaseReviewRepository | None,
) -> None:
    source = review.get("graph_source") or "none"

    if source == "manual":
        path = review.get("graph_storage_path")
        if not path:
            st.info("La revisión indica un gráfico manual, pero no existe ruta almacenada.")
            return
        if review_repo is None:
            st.warning("Supabase no está configurado; no es posible recuperar el gráfico.")
            return
        try:
            content = review_repo.download_html(str(path))
            graph_format = str(review.get("graph_format") or "html")
            graph_id = str(review.get("id") or path)
            if st.button(
                "⛶ Ver gráfico en pantalla grande",
                key=f"expand-manual-{graph_id}",
                use_container_width=True,
            ):
                large_graph_dialog(
                    content,
                    graph_format=graph_format,
                    graph_key=f"manual-{graph_id}",
                    equipment_label=str(
                        review.get("equipment_label") or "Caudalímetro"
                    ),
                )
            render_stored_graph(
                content,
                graph_format=graph_format,
                key=f"manual-{graph_id}",
            )
        except Exception as exc:
            st.error(f"No fue posible recuperar el HTML desde Supabase: {exc}")
        return

    if source == "sharepoint_link":
        original_url = str(review.get("graph_original_url") or "").strip()
        if original_url:
            st.link_button(
                "Abrir vínculo original en Microsoft List / SharePoint",
                original_url,
                use_container_width=True,
            )

        cached_path = review.get("graph_storage_path")
        if cached_path and review_repo is not None:
            try:
                content = review_repo.download_html(str(cached_path))
                graph_format = str(review.get("graph_format") or "html")
                if graph_format == "plotly_json_gzip":
                    st.success("Gráfico Plotly optimizado y sincronizado en Supabase.")
                else:
                    st.success("HTML de SharePoint sincronizado en Supabase.")
                graph_id = str(review.get("id") or cached_path)
                if st.button(
                    "⛶ Ver gráfico en pantalla grande",
                    key=f"expand-sharepoint-{graph_id}",
                    use_container_width=True,
                ):
                    large_graph_dialog(
                        content,
                        graph_format=graph_format,
                        graph_key=f"sharepoint-{graph_id}",
                        equipment_label=str(
                            review.get("equipment_label") or "Caudalímetro"
                        ),
                    )
                render_stored_graph(
                    content,
                    graph_format=graph_format,
                    key=f"sharepoint-local-{graph_id}",
                )
                return
            except Exception as exc:
                st.warning(f"No fue posible abrir la copia HTML almacenada: {exc}")

        st.info(
            "Pendiente de importación automática desde SharePoint. "
            "El gráfico aparecerá aquí cuando el agente de sincronización lo procese."
        )
        return

    if source == "sharepoint":
        st.info(
            "Esta revisión proviene de la integración SharePoint anterior. "
            "Registre el vínculo como 'Vínculo MS List / SharePoint' para usar "
            "la sincronización local por Microsoft Edge."
        )
        return

    st.info("Esta revisión no tiene gráfico comparativo asociado.")



def render_connection_diagnostics(
    raw_inventory: pd.DataFrame | None = None,
    key_column: str | None = None,
    system_column: str | None = None,
    name_column: str | None = None,
) -> None:
    st.subheader("Diagnóstico de conexiones")
    st.write(
        "Esta vista prueba cada dependencia por separado. No modifica la geodatabase ni las revisiones."
    )
    st.caption(
        f"Fuente activa para el inventario: {settings.meter_data_source.upper()}"
    )

    sql_col, inv_col, rev_col, sp_col = st.columns(4)

    with sql_col:
        st.markdown("#### SQL Server / Geodatabase")
        if settings.demo_mode:
            status_badge("Modo demo: SQL no se consulta", "info")
        elif not settings.sql_configured:
            status_badge("No configurado", "warning")
        else:
            sql_repository = SqlMeterRepository(settings)
            driver_ready, driver_message = sql_repository.driver_status()
            if settings.meter_data_source == "supabase":
                st.caption(
                    "El inventario usa Supabase. SQL directo no es necesario "
                    "en este entorno; la geodatabase se sincroniza desde la red AyA."
                )
            if not driver_ready:
                status_badge(
                    "Conexión SQL directa no disponible en este entorno",
                    "error" if settings.meter_data_source == "sql" else "info",
                )
                st.caption(driver_message)
            else:
                st.caption(driver_message)
                if st.button("Probar SQL Server", use_container_width=True):
                    ok, message = sql_repository.ping()
                    status_badge(
                        message,
                        "success" if ok else (
                            "warning" if settings.meter_data_source == "supabase" else "error"
                        ),
                    )
        st.caption("La prueba SQL directa requiere acceso a la red AyA.")

    with inv_col:
        st.markdown("#### Supabase · inventario")
        if not settings.supabase_configured:
            status_badge("No configurado", "warning")
        elif st.button("Probar inventario", use_container_width=True):
            ok, message = get_supabase_meter_repo(settings).ping()
            status_badge(message, "success" if ok else "error")

    with rev_col:
        st.markdown("#### Supabase · revisiones")
        if not settings.supabase_configured:
            status_badge("No configurado", "warning")
        elif st.button("Probar revisiones", use_container_width=True):
            ok, message = get_supabase_repo(settings).ping()
            status_badge(message, "success" if ok else "error")

    with sp_col:
        st.markdown("#### Agente SharePoint")
        agent_status_summary = "No comprobado"
        if not settings.supabase_configured:
            status_badge("No es posible comprobarlo sin Supabase", "warning")
            agent_status_summary = "Sin comprobación"
        else:
            try:
                heartbeats = get_supabase_repo(settings).agent_heartbeats(
                    active_within_seconds=180
                )
                active_agents = [
                    item for item in heartbeats if item.get("active")
                ]

                if active_agents:
                    agent = active_agents[0]
                    host = str(agent.get("hostname") or "equipo sin nombre")
                    age = agent.get("age_seconds")
                    version = str(agent.get("version") or "—")
                    status_badge(f"Agente activo · {host}", "success")
                    if age is not None:
                        st.caption(
                            f"Última señal: hace {int(age)} s · Versión {version}"
                        )
                    else:
                        st.caption(f"Versión {version}")
                    agent_status_summary = f"Activo · {host}"
                elif heartbeats:
                    agent = heartbeats[0]
                    host = str(agent.get("hostname") or "equipo sin nombre")
                    age = agent.get("age_seconds")
                    status_badge("Agente registrado, pero sin actividad reciente", "warning")
                    if age is not None:
                        st.caption(
                            f"Última señal conocida: {host} · hace {int(age)} s"
                        )
                    else:
                        st.caption(f"Último equipo registrado: {host}")
                    agent_status_summary = "Registrado, inactivo"
                else:
                    status_badge("No se detecta un agente registrado", "warning")
                    st.caption(
                        "Streamlit Cloud no puede inspeccionar directamente la PC. "
                        "La comprobación se realiza mediante la señal de vida que "
                        "el agente publica en Supabase."
                    )
                    agent_status_summary = "No detectado"
            except Exception as exc:
                status_badge("No fue posible comprobar el agente", "error")
                st.caption(str(exc))
                agent_status_summary = "Error de comprobación"

    st.markdown("#### Estado de configuración")
    st.dataframe(
        pd.DataFrame(
            [
                {"Componente": "Fuente activa de inventario", "Configurado": settings.meter_data_source},
                {"Componente": "SQL Server", "Configurado": settings.sql_configured},
                {"Componente": "Supabase", "Configurado": settings.supabase_configured},
                {
                    "Componente": "Tabla inventario Supabase",
                    "Configurado": settings.supabase_meters_table,
                },
                {
                    "Componente": "Agente SharePoint",
                    "Configurado": agent_status_summary,
                },
                {"Componente": "Modo demo", "Configurado": settings.demo_mode},
                {
                    "Componente": "Contraseña de acceso",
                    "Configurado": bool(settings.app_password),
                },
            ]
        ),
        hide_index=True,
        width="stretch",
    )

    st.markdown("#### Verificación del inventario recibido")
    if st.button("Recargar inventario", key="diagnostic-refresh"):
        load_meters.clear()
        st.rerun()
    if raw_inventory is None:
        st.warning("No se pudo consultar la fuente activa del inventario.")
        return
    if raw_inventory.empty:
        st.warning("La fuente activa no devolvió equipos.")
        return
    identified = raw_inventory.apply(
        lambda row: meter_is_usable(row, system_column, name_column), axis=1
    )
    mapped = raw_inventory.apply(meter_has_valid_wgs84, axis=1)
    m1, m2, m3 = st.columns(3)
    m1.metric("Registros recibidos", len(raw_inventory))
    m2.metric("Equipos identificados", int(identified.sum()))
    m3.metric("Identificados sin ubicación", int((identified & ~mapped).sum()))
    st.caption(
        "Un equipo identificado permanece disponible en el selector y Dashboard aunque "
        "no pueda ubicarse en el mapa. Esta comprobación no modifica los datos."
    )
    query = st.text_input(
        "Buscar en el inventario recibido",
        placeholder="Ej.: Tanque Pozos o Santa Ana",
        key="diagnostic-inventory-search",
    )
    result_rows = []
    for idx, row in raw_inventory.iterrows():
        if query.strip() and not meter_matches_search(row, query, system_column, name_column):
            continue
        result_rows.append({
            "ID equipo": str(row.get(key_column, "")) if key_column else "",
            "Sistema": meter_system(row, system_column) or "Sin sistema",
            "Equipo": meter_name(row, name_column) or "Sin nombre",
            "En inventario operativo": "Sí" if identified.loc[idx] else "No: sin nombre ni sistema",
            "Ubicación WGS84": "Válida" if mapped.loc[idx] else "Sin coordenadas válidas",
        })
    if result_rows:
        st.dataframe(pd.DataFrame(result_rows), hide_index=True, width="stretch")
    else:
        st.info(
            "No hay coincidencias en la fuente activa. Si el equipo existe en SQL, "
            "verifique la sincronización desde la red AyA."
        )


st.sidebar.title("Seguimiento de Caudalímetros")
if settings.demo_mode:
    st.sidebar.warning("Modo demostración activo.")
else:
    st.sidebar.info(
        f"Fuente de inventario: {settings.meter_data_source.upper()}"
    )

page = st.sidebar.radio(
    "Vista",
    ["Revisión de equipo", "Ficha e historial", "Dashboard", "Diagnóstico"],
)

try:
    with st.spinner("Cargando inventario de caudalímetros..."):
        meters = load_meters(settings)
except Exception as exc:
    if page == "Diagnóstico":
        render_connection_diagnostics()
        st.stop()
    st.error("No fue posible cargar el inventario de caudalímetros.")
    st.exception(exc)
    if settings.meter_data_source == "supabase":
        st.info(
            "Verifique que haya ejecutado supabase_schema.sql y que la tabla "
            f"public.{settings.supabase_meters_table} haya sido alimentada con "
            "sincronizar_caudalimetros.py desde una computadora dentro de la red AyA."
        )
    else:
        st.info(
            "La conexión directa a SQL requiere un controlador ODBC de Microsoft "
            "instalado y acceso a la red AyA. Para Streamlit Cloud configure "
            "app.data_source = 'supabase' y sincronice el inventario desde la red AyA."
        )
    st.stop()

if meters.empty:
    if page == "Diagnóstico":
        render_connection_diagnostics(meters)
        st.stop()
    if settings.meter_data_source == "supabase":
        st.warning(
            "Supabase todavía no contiene caudalímetros. Ejecute "
            "sincronizar_caudalimetros.py desde una computadora con acceso al SQL de AyA."
        )
    else:
        st.warning("La consulta SQL no devolvió caudalímetros.")
    st.stop()

meters = meters.reset_index(drop=True)
try:
    key_column = determine_key_column_from_frame(meters, settings.sql_key_field)
except ValueError:
    if page == "Diagnóstico":
        key_column = None
    else:
        raise

columns = [str(column) for column in meters.columns]
system_column = find_column(
    columns,
    [
        "OBSERVACIO",
        "OBSERVACION",
        "Observacio",
        "Observacion",
        "Sistema_De_Abastecimiento",
        "Sistema de Abastecimiento",
        "SISTEMA_DE_ABASTECIMIENTO",
        "Código_Sistema",
        "Codigo_Sistema",
        "CODIGO_SISTEMA",
        "Sistema",
        "SISTEMA",
        "NOMBRE_SISTEMA",
    ],
)
name_column = find_column(
    columns,
    [
        "DESCRIPCIO",
        "DESCRIPCION",
        "Descripcion",
        "Descripción",
        "Nombre_Caudalimetro",
        "Nombre del Caudalímetro",
        "NOMBRE_CAUDALIMETRO",
        "Nombre_Equipo",
        "NOMBRE_EQUIPO",
        "Nombre",
        "NOMBRE",
        "DESCRIPCION",
        "Descripción",
        "UBICACION",
    ],
)

if page == "Diagnóstico":
    render_connection_diagnostics(meters, key_column, system_column, name_column)
    st.stop()

raw_meter_count = len(meters)
usable_mask = meters.apply(
    lambda row: meter_is_usable(
        row,
        system_column=system_column,
        name_column=name_column,
    ),
    axis=1,
)
meters = meters[usable_mask].reset_index(drop=True)
excluded_meter_count = raw_meter_count - len(meters)

if meters.empty:
    st.warning(
        "El inventario no contiene caudalímetros identificados por nombre o sistema."
    )
    st.stop()

if excluded_meter_count:
    st.sidebar.caption(
        f"Inventario operativo: {len(meters)} equipo(s) · "
        f"{excluded_meter_count} registro(s) omitido(s) por falta de identificación."
    )

unmapped_count = int((~meters.apply(meter_has_valid_wgs84, axis=1)).sum())
if unmapped_count:
    st.sidebar.caption(
        f"{unmapped_count} equipo(s) sin ubicación WGS84 válida; "
        "sus fichas están disponibles."
    )

if page == "Dashboard":
    if st.sidebar.button("Actualizar datos", key="dashboard-refresh"):
        load_meters.clear()
        load_dashboard_reviews.clear()
        st.rerun()
    if not settings.supabase_configured and not settings.demo_mode:
        st.title("Dashboard")
        st.warning("Configure Supabase para consultar las revisiones y sus estados.")
        st.stop()
    try:
        with st.spinner("Cargando el historial de revisiones..."):
            dashboard_reviews = [] if settings.demo_mode else load_dashboard_reviews(settings)
    except Exception as exc:
        st.error("No fue posible cargar las revisiones del Dashboard.")
        st.exception(exc)
        st.stop()
    dashboard_inventory = [
        {
            **row.to_dict(),
            "ID equipo": str(row.get(key_column)),
            "Sistema": meter_system(row, system_column) or "Sin sistema",
            "Equipo": meter_name(row, name_column) or str(row.get(key_column)),
            "Estado inventario": first_nonempty(row, ["Estado", "ESTADO", "Estado_Equipo", "ESTADO_EQUIPO"]) or "Sin dato",
        }
        for _, row in meters.iterrows()
    ]
    if settings.demo_mode:
        st.info("Modo demostración: se muestran los equipos de ejemplo sin revisiones almacenadas.")
    render_dashboard(dashboard_inventory, dashboard_reviews)
    st.stop()

pending_map_equipment_key = st.session_state.pop(
    "_pending_map_equipment_key",
    None,
)
if pending_map_equipment_key:
    st.session_state["meter_search_text"] = ""
    st.session_state["meter_system_filter"] = "Todos"

st.sidebar.markdown("### Buscar equipo")
search_text = st.sidebar.text_input(
    "Sistema o nombre",
    placeholder="Ej.: ME-A-16, Potrerillos, CNP 1",
    key="meter_search_text",
)

filtered_meters = meters.copy()
if system_column:
    system_values = sorted(
        {
            str(value).strip()
            for value in meters[system_column].dropna().tolist()
            if str(value).strip()
        },
        key=lambda value: search_normalized(value),
    )
    system_options = ["Todos"] + system_values
    if st.session_state.get("meter_system_filter") not in system_options:
        st.session_state["meter_system_filter"] = "Todos"
    selected_system = st.sidebar.selectbox(
        "Sistema de Abastecimiento",
        options=system_options,
        format_func=system_display_label,
        key="meter_system_filter",
    )
    if selected_system != "Todos":
        filtered_meters = filtered_meters[
            filtered_meters[system_column].astype(str).str.strip() == selected_system
        ]
else:
    st.sidebar.caption(
        "No se identificó una columna específica de Sistema de Abastecimiento."
    )

if search_text.strip():
    mask = filtered_meters.apply(
        lambda row: meter_matches_search(
            row,
            search_text,
            system_column,
            name_column,
        ),
        axis=1,
    )
    filtered_meters = filtered_meters[mask]

if filtered_meters.empty:
    st.sidebar.warning("No se encontraron caudalímetros con ese sistema o nombre.")
    st.stop()

candidate_indices = sorted(
    filtered_meters.index.tolist(),
    key=lambda idx: search_normalized(
        meter_label(
            meters.loc[idx],
            key_column,
            system_column,
            name_column,
        )
    ),
)

active_review_index = st.session_state.get(
    "_active_review_equipment_index"
)

if page == "Revisión de equipo":
    if active_review_index not in meters.index:
        existing_selector_index = st.session_state.get("meter_selector_index")
        if existing_selector_index in candidate_indices:
            active_review_index = existing_selector_index
        else:
            active_review_index = candidate_indices[0]
        st.session_state["_active_review_equipment_index"] = active_review_index

    # Si un filtro deja fuera al equipo activo, se adopta el primer resultado
    # del filtro sin abrir una advertencia adicional.
    if (
        not pending_map_equipment_key
        and active_review_index not in candidate_indices
    ):
        active_review_index = candidate_indices[0]
        st.session_state["_active_review_equipment_index"] = active_review_index

    if pending_map_equipment_key:
        pending_matches = [
            idx
            for idx in candidate_indices
            if str(meters.loc[idx].get(key_column))
            == str(pending_map_equipment_key)
        ]
        if pending_matches:
            target_index = pending_matches[0]
            st.session_state["meter_selector_index"] = target_index
            st.session_state["_pending_equipment_change_index"] = target_index

    if st.session_state.get("meter_selector_index") not in candidate_indices:
        st.session_state["meter_selector_index"] = active_review_index
else:
    if st.session_state.get("meter_selector_index") not in candidate_indices:
        st.session_state["meter_selector_index"] = candidate_indices[0]

selector_sync_index = st.session_state.pop("_selector_sync_index", None)
if selector_sync_index in candidate_indices:
    st.session_state["meter_selector_index"] = selector_sync_index

requested_index = st.sidebar.selectbox(
    "Caudalímetro / nombre",
    options=candidate_indices,
    key="meter_selector_index",
    format_func=lambda idx: meter_label(
        meters.loc[idx],
        key_column,
        system_column,
        name_column,
    ),
)

if page == "Revisión de equipo":
    if requested_index != active_review_index:
        st.session_state["_pending_equipment_change_index"] = requested_index

    pending_change_index = st.session_state.get(
        "_pending_equipment_change_index"
    )
    if (
        pending_change_index in meters.index
        and pending_change_index != active_review_index
    ):
        confirm_equipment_change_dialog(
            int(active_review_index),
            int(pending_change_index),
            meters,
            key_column,
            system_column,
            name_column,
        )
        selected_index = int(active_review_index)
    else:
        selected_index = int(active_review_index)
else:
    selected_index = requested_index

selected_row = meters.loc[selected_index]
equipment_key = str(selected_row.get(key_column))
selected_system_name = meter_system(selected_row, system_column)
selected_meter_name = meter_name(selected_row, name_column)
snapshot = snapshot_from_row(selected_row.to_dict())

# El formulario nuevo cambia de identidad al cambiar de equipo.
# Descarta widgets sin guardar para no mezclarlos con la última ficha de otro activo.
if page == "Revisión de equipo":
    if (st.session_state.pop("_reset_new_form_next_run", False)
            or st.session_state.get("_new_form_equipment_key") != equipment_key):
        for widget_key in list(st.session_state.keys()):
            if str(widget_key).startswith("new-"):
                del st.session_state[widget_key]
        st.session_state["_new_form_equipment_key"] = equipment_key

st.sidebar.caption(f"Resultados: {len(filtered_meters)} equipo(s)")
if st.sidebar.button("Actualizar datos"):
    load_meters.clear()
    load_latest_equipment_review.clear()
    load_equipment_control_defaults.clear()
    st.session_state["_reset_new_form_next_run"] = True
    st.rerun()


st.title("Control de revisión de caudalímetros")
st.caption(
    "Los atributos del inventario provienen de la geodatabase y son únicamente de lectura. "
    "En Streamlit Cloud se consulta la copia operacional sincronizada en Supabase; "
    "las revisiones y su historial se almacenan separadamente."
)


if page == "Revisión de equipo":
    st.subheader("Revisión de equipo")

    # Referencia del activo: mapa y atributos siempre visibles en la parte superior.
    top_map, top_data = st.columns([0.48, 0.52], gap="large")
    with top_map:
        st.markdown("#### Ubicación del equipo")
        clicked_equipment_key = render_review_equipment_map(
            selected_row,
            meters,
            key_column=key_column,
            system_column=system_column,
            name_column=name_column,
            height=390,
        )
        if (
            clicked_equipment_key
            and str(clicked_equipment_key) != equipment_key
            and not st.session_state.get("_pending_equipment_change_index")
            and str(clicked_equipment_key)
            != str(st.session_state.get("_last_map_clicked_equipment_key") or "")
        ):
            st.session_state["_last_map_clicked_equipment_key"] = str(
                clicked_equipment_key
            )
            st.session_state["_pending_map_equipment_key"] = str(
                clicked_equipment_key
            )
            st.rerun()

    with top_data:
        st.markdown("#### Atributos de la geodatabase")
        readonly_snapshot(snapshot, title="Datos del inventario")

    st.markdown("---")
    st.subheader("Formulario de revisión")
    # Encabezado destacado: deja claro a qué caudalímetro se aplican los cambios.
    active_equipment_name = html.escape(
        selected_meter_name or "Sin nombre registrado"
    )
    active_equipment_system = (
        "<div class='equipment-review-focus__system'>"
        "Sistema de Abastecimiento: "
        f"<strong>{html.escape(selected_system_name)}</strong></div>"
        if selected_system_name
        else ""
    )
    st.html(
        "<div class='equipment-review-focus' role='group' "
        "aria-label='Equipo seleccionado para revisión'>"
        "<div class='equipment-review-focus__label'>Equipo en revisión</div>"
        f"<div class='equipment-review-focus__name'>{active_equipment_name}</div>"
        f"{active_equipment_system}"
        "</div>"
    )

    new_form_prefix = f"new-{equipment_key}"
    last_review: dict[str, Any] | None = None
    equipment_defaults: dict[str, str] = {}
    if settings.supabase_configured and not settings.demo_mode:
        try:
            last_review = load_latest_equipment_review(settings, equipment_key)
            equipment_defaults = load_equipment_control_defaults(settings, equipment_key)
        except Exception as exc:
            st.warning(
                "No se pudo recuperar la última ficha guardada de este equipo. "
                f"Compruebe Supabase: {exc}"
            )
    previous = review_prefill_values(last_review, equipment_defaults)

    if last_review:
        stamp = (
            last_review.get("review_date")
            or str(last_review.get("reviewed_at") or "")[:10]
        )
        reviewer = str(last_review.get("reviewed_by") or "Sin responsable registrado")
        st.info(
            f"Datos precargados de la última revisión del equipo "
            f"({stamp or 'fecha no registrada'}; {reviewer}). "
            "Verifique y actualice cada condición antes de guardar una nueva revisión. "
            "La ficha histórica no se modifica."
        )
    else:
        st.caption(
            "No hay revisiones previas de este equipo. "
            "Los aspectos de reparación se muestran inicialmente pendientes."
        )

    saved_notice = st.session_state.pop("_new_review_saved_notice", None)
    if saved_notice:
        st.success(saved_notice)

    form_left, form_right = st.columns(2, gap="large")
    with form_left:
        st.markdown("### CONTROL GENERAL DE LA REVISIÓN")
        control_fields = render_control_general_equipment(
            new_form_prefix, previous
        )
        maintenance_fields = render_maintenance_section(
            new_form_prefix, previous, equipment_type=control_fields["equipment_type"]
        )

    with form_right:
        repair_fields = render_repairs_section(
            new_form_prefix, previous if last_review else None
        )
        technical_errors: list[str] = []
        equipment_fields = render_equipment_generalities(
            new_form_prefix, control_fields["equipment_type"], previous,
            inventory_snapshot=snapshot,
            technical_ready=technical_schema_ready_for_form(),
            other_asset_ready=other_asset_schema_ready_for_form(),
            field_errors=technical_errors,
        )

        st.markdown("### MEDICIÓN PUNTUAL COMPARATIVA")
        st.caption(
            "Seleccione una de las dos formas de documentar la medición: "
            "un valor puntual de caudal o un registro temporal mediante gráfico."
        )
        prior_mode = infer_measurement_mode(previous)
        measurement_mode = st.radio(
            "Modalidad de medición",
            options=list(MEASUREMENT_MODES),
            index=(list(MEASUREMENT_MODES).index(prior_mode)
                   if prior_mode in MEASUREMENT_MODES else None),
            format_func=lambda mode: MEASUREMENT_MODE_LABELS[mode],
            horizontal=True,
            key=f"new-measurement-mode-{equipment_key}",
        )

        point_flow_lps = None
        point_observations = ""
        register_measurement_point = False
        measurement_latitude_text = ""
        measurement_longitude_text = ""
        measurement_location_notes = ""
        rectification_status = "No se ha realizado"
        rectification_equipment = ""
        measurement_quality = None
        last_maintenance_date = None
        graph_option = "Sin gráfico"
        uploaded_html = None
        sharepoint_url = ""
        sharepoint_item_id = None
        sharepoint_file_name = None

        if measurement_mode == "puntual":
            st.markdown("#### Medición puntual de caudal")
            point_flow_lps = st.number_input(
                "Caudal medido (L/s)",
                min_value=0.0,
                value=(float(previous["point_flow_lps"])
                       if previous.get("point_flow_lps") is not None else None),
                step=0.1,
                format="%.3f",
                placeholder="Ingrese el caudal medido",
                key=f"new-point-flow-{equipment_key}",
            )
            point_observations = st.text_area(
                "Observaciones de la medición puntual",
                value=str(previous.get("point_observations") or ""),
                placeholder="Condiciones hidráulicas, instrumento utilizado u otras observaciones",
                key=f"new-point-observations-{equipment_key}",
            )

            st.markdown("#### Ubicación (opcional)")
            register_measurement_point = st.checkbox(
                "Registrar un punto de medición distinto o complementario al macromedidor",
                value=(previous.get("measurement_latitude") is not None
                       and previous.get("measurement_longitude") is not None),
                key=f"new-point-location-{equipment_key}",
            )
            if register_measurement_point:
                meter_lat = selected_row.get("LATITUD")
                meter_lon = selected_row.get("LONGITUD")
                if meter_has_valid_wgs84(selected_row):
                    st.caption(
                        f"Referencia del macromedidor: {float(meter_lat):.6f}, "
                        f"{float(meter_lon):.6f}. Ingrese abajo el punto real de la medición."
                    )
                p1, p2 = st.columns(2)
                measurement_latitude_text = p1.text_input(
                    "Latitud WGS84",
                    value=(str(previous["measurement_latitude"])
                           if previous.get("measurement_latitude") is not None else ""),
                    placeholder="Ej.: 9.928100",
                    key=f"new-point-lat-{equipment_key}",
                )
                measurement_longitude_text = p2.text_input(
                    "Longitud WGS84",
                    value=(str(previous["measurement_longitude"])
                           if previous.get("measurement_longitude") is not None else ""),
                    placeholder="Ej.: -84.090700",
                    key=f"new-point-lon-{equipment_key}",
                )
                measurement_location_notes = st.text_input(
                    "Referencia del punto de medición",
                    value=str(previous.get("measurement_location_notes") or ""),
                    placeholder="Ej.: válvula, hidrante, cámara o punto aguas abajo",
                    key=f"new-point-reference-{equipment_key}",
                )

        elif measurement_mode == "temporal":
            st.markdown("#### Medición temporal con gráfico")
            rectification_status = st.radio(
                "¿El equipo se ha logrado rectificar con otro equipo de forma simultánea?",
                options=list(RECTIFICATION_VALUES),
                index=_rectification_index(previous.get("rectification_status")),
                horizontal=True,
                key=f"new-rectification-{equipment_key}",
            )
            if rectification_status == "Sí, con medición simultánea":
                rectification_equipment = st.text_input(
                    "¿Con cuál equipo se realizó la rectificación?",
                    value=str(previous.get("rectification_equipment") or ""),
                    placeholder="Ej.: ultrasónico portátil / marca-modelo / código interno",
                    key=f"new-rectification-equipment-{equipment_key}",
                )
                g1, g2 = st.columns(2)
                measurement_quality = g1.selectbox(
                    "Calidad de medición",
                    options=list(QUALITY_VALUES),
                    index=_quality_index(previous.get("measurement_quality")),
                    key=f"new-quality-{equipment_key}",
                )
                last_maintenance_date = g2.date_input(
                    "Fecha del último mantenimiento / medición",
                    value=_review_date_value(previous.get("last_maintenance_date")),
                    max_value=local_today(),
                    key=f"new-maintenance-date-{equipment_key}",
                )

            st.markdown("#### Gráfico comparativo")
            previous_graph_source = str(previous.get("graph_source") or "none")
            graph_option = st.radio(
                "Origen del gráfico",
                ["Cargar archivo HTML", "Vínculo MS List / SharePoint"],
                index=(1 if previous_graph_source in ("sharepoint", "sharepoint_link")
                       else 0),
                horizontal=True,
                key=f"new-graph-origin-{equipment_key}",
            )
            if previous_graph_source == "manual":
                st.caption(
                    "El último gráfico HTML está guardado en la ficha anterior. "
                    "Para asociar un gráfico a esta nueva revisión, cargue el archivo de nuevo."
                )
            if graph_option == "Cargar archivo HTML":
                uploaded_html = st.file_uploader(
                    "Archivo HTML de comparación",
                    type=["html", "htm"],
                    key=f"new-graph-html-{equipment_key}",
                    help=(
                        "Se almacenará en un bucket privado de Supabase "
                        "y se mostrará dentro de la ficha."
                    ),
                )
                if uploaded_html:
                    validation = validate_html_file(
                        uploaded_html.name, uploaded_html.getvalue()
                    )
                    if validation.ok:
                        status_badge("HTML válido para carga", "success")
                    else:
                        for error in validation.errors:
                            st.error(error)
            else:
                sharepoint_url = st.text_input(
                    "Hipervínculo del archivo HTML en Microsoft List / SharePoint",
                    value=str(previous.get("graph_original_url") or ""),
                    placeholder=(
                        "https://...sharepoint.com/.../Attachments/"
                        "2324/grafico.html?web=1"
                    ),
                    key=f"new-graph-sharepoint-{equipment_key}",
                )
                parsed_link = parse_sharepoint_attachment_url(sharepoint_url)
                if sharepoint_url.strip():
                    if parsed_link is None:
                        st.warning(
                            "El vínculo debe ser HTTPS y pertenecer a un dominio *.sharepoint.com."
                        )
                    elif parsed_link.get("item_id"):
                        st.caption(
                            f"ID de Microsoft List detectado: {parsed_link['item_id']} · "
                            f"Archivo: {parsed_link.get('file_name') or 'no identificado'}"
                        )
                    else:
                        st.caption(
                            "El vínculo se guardará, aunque no se pudo extraer "
                            "automáticamente el ID del elemento."
                        )
                st.info(
                    "El vínculo se guardará y el agente de sincronización importará "
                    "automáticamente el gráfico desde SharePoint hacia Supabase."
                )

        notes = st.text_area(
            "Observaciones adicionales",
            value=str(previous.get("notes") or ""),
            height=90,
            key=f"{new_form_prefix}-notes",
        )

    st.markdown("---")
    st.markdown("### FIRMA Y CIERRE DE LA REVISIÓN")
    sig1, sig2 = st.columns(2)
    reviewed_by = sig1.selectbox(
        "Responsable de la revisión (firma)",
        options=("", *AUTHORIZED_REVIEWERS),
        format_func=lambda value: value or "Seleccione una persona autorizada",
        key=f"{new_form_prefix}-reviewed-by",
    )
    signed_review_date = sig2.date_input(
        "Fecha de la revisión del equipo",
        value=local_today(),
        max_value=local_today(),
        key=f"{new_form_prefix}-review-date",
    )
    st.caption(
        "La firma identifica a la persona que realizó la revisión general, "
        "aunque no se haya efectuado una medición simultánea."
    )

    st.markdown("---")
    save_disabled = not settings.supabase_configured
    if save_disabled:
        st.warning(
            "Supabase no está configurado. El formulario puede revisarse, "
            "pero no se habilita el guardado."
        )

    if st.button(
        "Guardar revisión",
        type="primary",
        use_container_width=True,
        disabled=save_disabled,
    ):
        data = {
            "rectification_status": rectification_status,
            "rectification_equipment": rectification_equipment,
            "is_ultrasonic": equipment_fields["is_ultrasonic"],
            "circumference_mm": equipment_fields["circumference_mm"],
            "wall_thickness_mm": equipment_fields["wall_thickness_mm"],
            "transducer_distance_mm": equipment_fields["transducer_distance_mm"],
            "measurement_quality": measurement_quality,
        }
        validation = validate_review(data)
        errors = list(validation.errors)
        errors.extend(technical_errors)
        errors.extend(
            validate_review_signature(
                reviewed_by, signed_review_date, today=local_today()
            ).errors
        )
        if control_fields.get("equipment_type") == "No definido":
            errors.append("Seleccione el tipo de equipo.")
        if (
            repair_fields.get("repair_spare_part_required")
            and not repair_fields.get("repair_spare_part_detail")
        ):
            errors.append("Indique cuál repuesto particular requiere el equipo.")

        measurement_latitude = None
        measurement_longitude = None
        if register_measurement_point:
            (
                measurement_latitude,
                measurement_longitude,
                coordinate_validation,
            ) = parse_measurement_coordinates(
                measurement_latitude_text,
                measurement_longitude_text,
            )
            errors.extend(coordinate_validation.errors)

        graph_source = "none"
        graph_storage_path = None

        if graph_option == "Cargar archivo HTML":
            if uploaded_html is None:
                errors.append("Seleccione un archivo HTML para el gráfico comparativo.")
            else:
                html_validation = validate_html_file(
                    uploaded_html.name,
                    uploaded_html.getvalue(),
                )
                errors.extend(html_validation.errors)
                graph_source = "manual"

        elif graph_option == "Vínculo MS List / SharePoint":
            parsed_link = parse_sharepoint_attachment_url(sharepoint_url)
            if not sharepoint_url.strip():
                errors.append(
                    "Ingrese el hipervínculo del archivo HTML en Microsoft List."
                )
            elif parsed_link is None:
                errors.append(
                    "El hipervínculo debe ser HTTPS y pertenecer "
                    "a un dominio *.sharepoint.com."
                )
            else:
                graph_source = "sharepoint_link"
                sharepoint_item_id = parsed_link.get("item_id")
                sharepoint_file_name = parsed_link.get("file_name")

        errors.extend(
            validate_measurement_method(
                measurement_mode, point_flow_lps, graph_source
            ).errors
        )
        if errors:
            for error in errors:
                st.error(error)
        else:
            review_repo = get_review_repo()
            if review_repo is None:
                st.error("Supabase no está configurado.")
            else:
                try:
                    if graph_source == "manual" and uploaded_html is not None:
                        graph_storage_path = review_repo.upload_html(
                            equipment_key=equipment_key,
                            filename=uploaded_html.name,
                            content=uploaded_html.getvalue(),
                        )

                    payload = {
                        "equipment_key": equipment_key,
                        "equipment_label": meter_label(
                            selected_row,
                            key_column,
                            system_column,
                            name_column,
                        ),
                        "sql_key_field": key_column,
                        "geodatabase_snapshot": snapshot,
                        "rectification_status": rectification_status,
                        "rectification_equipment": rectification_equipment or None,
                        "measurement_quality": measurement_quality,
                        "measurement_method": measurement_mode,
                        "point_flow_lps": (
                            float(point_flow_lps) if measurement_mode == "puntual"
                            and point_flow_lps is not None else None
                        ),
                        "point_observations": (
                            point_observations.strip() or None
                            if measurement_mode == "puntual" else None
                        ),
                        "graph_source": graph_source,
                        "graph_format": "html",
                        "graph_storage_path": graph_storage_path,
                        "sharepoint_item_id": sharepoint_item_id,
                        "sharepoint_file_name": sharepoint_file_name,
                        "last_maintenance_date": (
                            last_maintenance_date.isoformat()
                            if last_maintenance_date
                            else None
                        ),
                        "notes": notes.strip() or None,
                        "reviewed_by": reviewed_by or None,
                        "review_date": signed_review_date.isoformat(),
                    }
                    if graph_source == "sharepoint_link":
                        payload["graph_original_url"] = sharepoint_url.strip()
                    if register_measurement_point:
                        payload["measurement_latitude"] = measurement_latitude
                        payload["measurement_longitude"] = measurement_longitude
                        payload["measurement_location_notes"] = (
                            measurement_location_notes.strip() or None
                        )

                    payload.update(control_fields)
                    payload.update(equipment_fields)
                    payload.update(maintenance_fields)
                    payload.update(repair_fields)

                    saved = review_repo.insert_review(payload)
                    load_dashboard_reviews.clear()
                    load_equipment_control_defaults.clear()
                    load_latest_equipment_review.clear()
                    st.session_state["_reset_new_form_next_run"] = True
                    st.session_state["_new_review_saved_notice"] = (
                        "Revisión guardada correctamente. "
                        f"ID: {saved.get('id', 'registrado')}. "
                        "La ficha se ha actualizado con los valores guardados."
                    )
                    st.rerun()
                except Exception as exc:
                    st.error(f"No fue posible guardar la revisión: {exc}")
                    if "caudalimetro_ultrasonic_values_chk" in str(exc):
                        st.info("Si la distancia de transductores está vacía o en cero, ejecute migration_20261230_optional_transducer_distance.sql en Supabase.")


elif page == "Ficha e historial":
    review_repo = get_review_repo()
    if review_repo is None:
        st.warning("Configure Supabase para consultar la ficha e historial.")
        st.stop()

    try:
        reviews = review_repo.list_reviews(equipment_key=equipment_key, limit=250)
    except Exception as exc:
        st.error(f"No fue posible consultar las revisiones en Supabase: {exc}")
        st.stop()

    ficha_title = meter_label(
        selected_row,
        key_column,
        system_column,
        name_column,
    )
    st.subheader(f"Ficha de revisión · {ficha_title}")

    action_message = st.session_state.pop("review_action_message", None)
    if action_message:
        st.success(str(action_message))

    if not reviews:
        review_summary(None)
        st.stop()

    def review_label(index: int) -> str:
        review = reviews[index]
        reviewed_at = review.get("review_date") or review.get("reviewed_at") or "Sin fecha"
        quality = (
            "No aplica"
            if review.get("rectification_status") == "No se ha realizado"
            else review.get("measurement_quality") or "Sin calidad"
        )
        mode = infer_measurement_mode(review)
        if mode == "puntual":
            flow = review.get("point_flow_lps")
            description = f"{flow} L/s" if flow is not None else "Medición puntual"
            return f"{reviewed_at} — {description}"
        return f"{reviewed_at} — {quality}"

    selected_review_index = st.selectbox(
        "Revisión a visualizar",
        options=list(range(len(reviews))),
        format_func=review_label,
    )
    review = reviews[selected_review_index]

    action_edit, action_delete, action_space = st.columns([0.20, 0.20, 0.60])
    with action_edit:
        if st.button(
            "✏️ Editar registro",
            use_container_width=True,
            key=f"edit-review-{review.get('id')}",
        ):
            edit_review_dialog(review, review_repo)
    with action_delete:
        if st.button(
            "🗑️ Eliminar registro",
            use_container_width=True,
            key=f"delete-review-open-{review.get('id')}",
        ):
            delete_review_dialog(review, review_repo)

    review_summary(review)

    # Misma cabecera visual que la vista de captura.
    top_map, top_data = st.columns([0.48, 0.52], gap="large")
    with top_map:
        st.markdown("#### Ubicación del equipo")
        render_meter_map(selected_row, height=390)

    with top_data:
        st.markdown("#### Atributos de la geodatabase")
        readonly_snapshot(
            review.get("geodatabase_snapshot") or snapshot,
            title="Datos guardados con la revisión",
        )

    st.markdown("---")
    detail_col, control_col = st.columns(2, gap="large")

    with detail_col:
        st.markdown("### Detalle de la revisión")
        selected_measurement_mode = infer_measurement_mode(review)
        detail_rows = [
            ("Modalidad de medición", (
                MEASUREMENT_MODE_LABELS.get(selected_measurement_mode, "No registrada")
            )),
            ("Caudal puntual (L/s)", (
                review.get("point_flow_lps")
                if selected_measurement_mode == "puntual" else None
            )),
            ("Rectificación", review.get("rectification_status")),
            ("Equipo usado para rectificar", review.get("rectification_equipment")),
            ("Tipo de equipo", review.get("equipment_type")),
            ("Número de serie", review.get("equipment_serial")),
            ("Calidad de medición", (
                "No aplica" if review.get("rectification_status") == "No se ha realizado"
                else review.get("measurement_quality")
            )),
            (
                "Último mantenimiento / medición",
                ("No aplica" if review.get("rectification_status") == "No se ha realizado"
                 else review.get("last_maintenance_date")),
            ),
            ("Revisado por (firma)", review.get("reviewed_by")),
            ("Fecha de revisión", (
                review.get("review_date")
                or review_date_local(review.get("reviewed_at"))
            )),
        ]
        st.dataframe(
            pd.DataFrame(detail_rows, columns=["Campo", "Valor"]),
            hide_index=True,
            width="stretch",
        )

        if selected_measurement_mode == "puntual":
            st.markdown("#### Resultado de medición puntual")
            if review.get("point_flow_lps") is not None:
                st.metric("Caudal medido", f"{float(review['point_flow_lps']):,.3f} L/s")
            if review.get("point_observations"):
                st.markdown("**Observaciones de la medición puntual**")
                st.write(review["point_observations"])

        if review.get("notes"):
            st.markdown("**Observaciones adicionales**")
            st.write(review.get("notes"))

        measurement_latitude = review.get("measurement_latitude")
        measurement_longitude = review.get("measurement_longitude")
        if measurement_latitude is not None and measurement_longitude is not None:
            st.markdown("### Punto puntual de medición")
            render_measurement_point_map(
                float(measurement_latitude),
                float(measurement_longitude),
            )
            if review.get("measurement_location_notes"):
                st.caption(str(review.get("measurement_location_notes")))

        render_review_maintenance_status(review)

    with control_col:
        render_review_repairs_status(review)
        render_review_generalities(review)

    st.markdown("---")
    if infer_measurement_mode(review) != "puntual":
        st.markdown("### Gráfico comparativo de mediciones")

        if (
            review.get("graph_source") == "sharepoint_link"
            and review.get("graph_original_url")
        ):
            cached_path = review.get("graph_storage_path")

            if cached_path:
                sync_left, sync_right = st.columns([0.72, 0.28])
                with sync_left:
                    st.success("Estado del gráfico: sincronizado.")
                with sync_right:
                    if st.button(
                        "Solicitar nueva sincronización",
                        key=f"resync-sharepoint-{review.get('id')}",
                        use_container_width=True,
                    ):
                        try:
                            review_repo.mark_review_graph_pending(str(review.get("id")))
                            st.success("Nueva sincronización solicitada.")
                            st.rerun()
                        except Exception as exc:
                            st.error(f"No fue posible solicitar la sincronización: {exc}")
            else:
                st.info("Estado del gráfico: pendiente de importación automática.")

        render_graph_for_review(review, review_repo)

        st.markdown("---")
    st.markdown("### Historial del equipo")
    history = pd.DataFrame(reviews)
    wanted = [
        "reviewed_at",
        "review_date",
        "measurement_method",
        "point_flow_lps",
        "point_observations",
        "measurement_quality",
        "equipment_type",
        "equipment_serial",
        "other_asset_number",
        "pipe_material",
        "circumference_mm",
        "wall_thickness_mm",
        "transducer_installation",
        "transducer_model",
        "transducer_serial",
        "ultrasonic_delta",
        "calibration_factor",
        "rectification_status",
        "maintenance_gel_applicable",
        "maintenance_gel_date",
        "maintenance_transducers_alignment_applicable",
        "maintenance_transducers_alignment_date",
        "maintenance_internal_download_date",
        "maintenance_simultaneous_installation_date",
        "maintenance_insertion_sensor_cleaning_date",
        "maintenance_solar_panel_applicable",
        "maintenance_solar_panel_cleaning_date",
        "maintenance_scada_working",
        "maintenance_scada_check_date",
        "repair_software_firmware_pending",
        "repair_perspective_pending",
        "repair_vision_cco_pending",
        "repair_vision_scada_vr2_pending",
        "repair_vision_reports_pending",
        "last_maintenance_date",
        "graph_source",
        "graph_original_url",
        "measurement_latitude",
        "measurement_longitude",
        "reviewed_by",
    ]
    existing = [column for column in wanted if column in history.columns]
    st.dataframe(history[existing], hide_index=True, width="stretch")
