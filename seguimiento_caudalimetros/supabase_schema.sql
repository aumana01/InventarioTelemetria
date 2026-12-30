create extension if not exists pgcrypto;

-- Copia operacional del inventario de caudalímetros.
-- Se alimenta desde la red AyA con sincronizar_caudalimetros.py.
create table if not exists public.caudalimetros (
    equipment_key text primary key,
    sql_key_field text not null,
    attributes jsonb not null default '{}'::jsonb,
    longitude double precision,
    latitude double precision,
    x_crtm05 double precision,
    y_crtm05 double precision,
    srid_original integer,
    synced_at timestamptz not null default now()
);

create index if not exists idx_caudalimetros_synced_at
    on public.caudalimetros (synced_at desc);

create table if not exists public.caudalimetro_revisiones (
    id uuid primary key default gen_random_uuid(),
    reviewed_at timestamptz not null default now(),
    equipment_key text not null,
    equipment_label text,
    sql_key_field text,
    geodatabase_snapshot jsonb not null default '{}'::jsonb,

    rectification_status text not null,
    rectification_equipment text,
    is_ultrasonic boolean not null default false,
    circumference_mm numeric,
    wall_thickness_mm numeric,
    transducer_distance_mm numeric,
    measurement_quality text,

    graph_source text not null default 'none',
    graph_format text not null default 'html',
    graph_storage_path text,
    graph_original_url text,
    sharepoint_item_id bigint,
    sharepoint_file_name text,

    measurement_latitude double precision,
    measurement_longitude double precision,
    measurement_location_notes text,
    measurement_method text,
    point_flow_lps numeric,
    point_observations text,

    last_maintenance_date date,
    failures text,
    notes text,
    reviewed_by text,
    review_date date,

    maintenance_gel_applicable boolean not null default true,
    maintenance_gel_date date,
    maintenance_transducers_alignment_applicable boolean not null default true,
    maintenance_transducers_alignment_date date,
    maintenance_internal_download_applicable boolean not null default true,
    maintenance_internal_download_date date,
    maintenance_simultaneous_installation_date date,
    maintenance_scada_working boolean,
    maintenance_scada_check_date date,
    maintenance_insertion_sensor_cleaning_date date,
    maintenance_solar_panel_applicable boolean not null default false,
    maintenance_solar_panel_cleaning_date date,

    data_perspective_visible boolean,
    data_perspective_check_date date,
    data_vision_cco_visible boolean,
    data_vision_cco_check_date date,
    data_vision_scada_vr2_visible boolean,
    data_vision_scada_vr2_check_date date,
    data_vision_reports_downloadable boolean,
    data_vision_reports_check_date date,

    repair_signal_pending boolean not null default false,
    repair_calibration_pending boolean not null default false,
    repair_power_pending boolean not null default false,
    repair_wiring_pending boolean not null default false,
    repair_software_firmware_pending boolean not null default false,
    repair_perspective_pending boolean not null default false,
    repair_vision_cco_pending boolean not null default false,
    repair_vision_scada_vr2_pending boolean not null default false,
    repair_vision_reports_pending boolean not null default false,
    repair_spare_part_required boolean not null default false,
    repair_spare_part_detail text,
    repair_temporary_replacement boolean not null default false,
    repair_permanent_replacement boolean not null default false,

    equipment_type text not null default 'No definido',
    equipment_serial text,
    other_asset_number text,
    transducer_serial text,
    transducer_installation text check (transducer_installation in ('V', 'Z')),
    transducer_model text,
    ultrasonic_delta numeric,
    pipe_material text,
    electromagnetic_diameter numeric,
    calibration_factor numeric,
    open_channel_height numeric,
    open_channel_width numeric,
    open_channel_x_downstream numeric,
    open_channel_y_downstream numeric,
    open_channel_surface_type text,
    insertion_depth numeric,
    insertion_diameter numeric,

    constraint caudalimetro_rectification_status_chk
      check (rectification_status in ('No se ha realizado', 'Sí, con medición simultánea')),
    constraint caudalimetro_measurement_quality_chk
      check (measurement_quality in ('Excelente', 'Buena', 'Regular', 'Mala')),
    constraint caudalimetro_measurement_method_chk
      check (measurement_method in ('puntual', 'temporal')),
    constraint caudalimetro_point_flow_chk
      check (point_flow_lps >= 0),
    constraint caudalimetro_graph_source_chk
      check (graph_source in ('none', 'manual', 'sharepoint', 'sharepoint_link')),
    constraint caudalimetro_graph_format_chk
      check (graph_format in ('html', 'plotly_json_gzip')),
    constraint caudalimetro_equipment_type_chk
      check (
        equipment_type in (
          'No definido',
          'Ultrasónico',
          'Electromagnético',
          'Canal Abierto',
          'Inserción'
        )
      ),
    constraint caudalimetro_ultrasonic_values_chk
      check (
        not is_ultrasonic
        or (
          coalesce(circumference_mm, 0) > 0
          and coalesce(wall_thickness_mm, 0) > 0
          and coalesce(transducer_distance_mm, 0) >= 0
        )
      )
);


-- Migración segura para instalaciones existentes.
-- Cuando no existe medición simultánea, la calidad es NULL.
alter table public.caudalimetro_revisiones
    alter column measurement_quality drop not null;

-- Fecha de firma de la revisión (distinta del timestamp automático reviewed_at).
alter table public.caudalimetro_revisiones
    add column if not exists review_date date;

-- Para registros históricos, inferir la fecha local de creación.
-- Se conservan los nombres de los responsables tal como fueron registrados.
update public.caudalimetro_revisiones
set review_date = (reviewed_at at time zone 'America/Costa_Rica')::date
where review_date is null;

alter table public.caudalimetro_revisiones
    add column if not exists graph_original_url text;

alter table public.caudalimetro_revisiones
    add column if not exists measurement_latitude double precision;

alter table public.caudalimetro_revisiones
    add column if not exists measurement_longitude double precision;

alter table public.caudalimetro_revisiones
    add column if not exists measurement_location_notes text;

alter table public.caudalimetro_revisiones
    add column if not exists measurement_method text,
    add column if not exists point_flow_lps numeric,
    add column if not exists point_observations text;

-- Permite distinguir las dos modalidades sin modificar registros históricos.
alter table public.caudalimetro_revisiones
    drop constraint if exists caudalimetro_measurement_method_chk;

alter table public.caudalimetro_revisiones
    add constraint caudalimetro_measurement_method_chk
      check (measurement_method in ('puntual', 'temporal'));

alter table public.caudalimetro_revisiones
    drop constraint if exists caudalimetro_point_flow_chk;

alter table public.caudalimetro_revisiones
    add constraint caudalimetro_point_flow_chk
      check (point_flow_lps >= 0);


alter table public.caudalimetro_revisiones
    add column if not exists graph_format text not null default 'html';

alter table public.caudalimetro_revisiones
    add column if not exists maintenance_gel_applicable boolean not null default true,
    add column if not exists maintenance_gel_date date,
    add column if not exists maintenance_transducers_alignment_applicable boolean not null default true,
    add column if not exists maintenance_transducers_alignment_date date,
    add column if not exists maintenance_internal_download_applicable boolean not null default true,
    add column if not exists maintenance_internal_download_date date,
    add column if not exists maintenance_simultaneous_installation_date date,
    add column if not exists maintenance_scada_working boolean,
    add column if not exists maintenance_scada_check_date date,
    add column if not exists maintenance_insertion_sensor_cleaning_date date,
    add column if not exists maintenance_solar_panel_applicable boolean not null default false,
    add column if not exists maintenance_solar_panel_cleaning_date date,
    add column if not exists data_perspective_visible boolean,
    add column if not exists data_perspective_check_date date,
    add column if not exists data_vision_cco_visible boolean,
    add column if not exists data_vision_cco_check_date date,
    add column if not exists data_vision_scada_vr2_visible boolean,
    add column if not exists data_vision_scada_vr2_check_date date,
    add column if not exists data_vision_reports_downloadable boolean,
    add column if not exists data_vision_reports_check_date date,
    add column if not exists repair_signal_pending boolean not null default false,
    add column if not exists repair_calibration_pending boolean not null default false,
    add column if not exists repair_power_pending boolean not null default false,
    add column if not exists repair_wiring_pending boolean not null default false,
    add column if not exists repair_software_firmware_pending boolean not null default false,
    add column if not exists repair_perspective_pending boolean not null default false,
    add column if not exists repair_vision_cco_pending boolean not null default false,
    add column if not exists repair_vision_scada_vr2_pending boolean not null default false,
    add column if not exists repair_vision_reports_pending boolean not null default false,
    add column if not exists repair_spare_part_required boolean not null default false,
    add column if not exists repair_spare_part_detail text,
    add column if not exists repair_temporary_replacement boolean not null default false,
    add column if not exists repair_permanent_replacement boolean not null default false,
    add column if not exists equipment_type text not null default 'No definido',
    add column if not exists equipment_serial text,
    add column if not exists other_asset_number text,
    add column if not exists transducer_serial text,
    add column if not exists transducer_installation text check (transducer_installation in ('V', 'Z')),
    add column if not exists transducer_model text,
    add column if not exists ultrasonic_delta numeric,
    add column if not exists pipe_material text,
    add column if not exists electromagnetic_diameter numeric,
    add column if not exists calibration_factor numeric,
    add column if not exists open_channel_height numeric,
    add column if not exists open_channel_width numeric,
    add column if not exists open_channel_x_downstream numeric,
    add column if not exists open_channel_y_downstream numeric,
    add column if not exists open_channel_surface_type text,
    add column if not exists insertion_depth numeric,
    add column if not exists insertion_diameter numeric;

alter table public.caudalimetro_revisiones
    drop constraint if exists caudalimetro_graph_source_chk;

alter table public.caudalimetro_revisiones
    add constraint caudalimetro_graph_source_chk
      check (graph_source in ('none', 'manual', 'sharepoint', 'sharepoint_link'));

alter table public.caudalimetro_revisiones
    drop constraint if exists caudalimetro_graph_format_chk;

alter table public.caudalimetro_revisiones
    add constraint caudalimetro_graph_format_chk
      check (graph_format in ('html', 'plotly_json_gzip'));

alter table public.caudalimetro_revisiones
    drop constraint if exists caudalimetro_equipment_type_chk;

alter table public.caudalimetro_revisiones
    add constraint caudalimetro_equipment_type_chk
      check (
        equipment_type in (
          'No definido',
          'Ultrasónico',
          'Electromagnético',
          'Canal Abierto',
          'Inserción'
        )
      );

-- Permite distancia de transductores sin dato (NULL) o cero.
-- Mantiene obligatorias las dimensiones positivas ya existentes.
alter table public.caudalimetro_revisiones
    drop constraint if exists caudalimetro_ultrasonic_values_chk;

alter table public.caudalimetro_revisiones
    add constraint caudalimetro_ultrasonic_values_chk
      check (
        not is_ultrasonic
        or (
          coalesce(circumference_mm, 0) > 0
          and coalesce(wall_thickness_mm, 0) > 0
          and coalesce(transducer_distance_mm, 0) >= 0
        )
      );

create index if not exists idx_caudalimetro_revisiones_equipment_date
    on public.caudalimetro_revisiones (equipment_key, reviewed_at desc);

insert into storage.buckets (id, name, public)
values ('caudalimetros-graficos', 'caudalimetros-graficos', false)
on conflict (id) do update set public = false;

-- La aplicación usa una service role key únicamente del lado servidor.
-- No exponga esa clave en HTML, JavaScript, GitHub ni en el navegador.

-- Historial de reportes por correo. No altera inventario ni revisiones existentes.
create table if not exists public.caudalimetro_reportes_envios (
    id uuid primary key,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now(),
    status text not null default 'prepared'
        check (status in ('prepared', 'accepted', 'error', 'unknown')),
    provider text not null default 'resend',
    provider_message_id text,
    sender text not null,
    recipients jsonb not null default '[]'::jsonb,
    cc jsonb not null default '[]'::jsonb,
    subject text not null,
    scope text,
    filters jsonb not null default '{}'::jsonb,
    total_rows integer not null,
    shown_rows integer not null,
    equipment_count integer not null,
    html_sha256 text not null,
    test_mode boolean not null default true,
    error text
);
create index if not exists idx_caudalimetro_reportes_envios_created
    on public.caudalimetro_reportes_envios (created_at desc);
alter table public.caudalimetro_reportes_envios enable row level security;
revoke all on table public.caudalimetro_reportes_envios from anon, authenticated;
grant select, insert, update on table public.caudalimetro_reportes_envios to service_role;
-- Solo el backend usa service_role. No almacene API keys ni credenciales aquí.
