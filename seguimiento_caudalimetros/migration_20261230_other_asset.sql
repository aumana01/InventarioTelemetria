-- Registra el activo encontrado durante una revisión sin modificar NIS ni la geodatabase.
-- Migración aditiva y segura para el histórico.
begin;

alter table public.caudalimetro_revisiones
    add column if not exists other_asset_number text;

notify pgrst, 'reload schema';

commit;
