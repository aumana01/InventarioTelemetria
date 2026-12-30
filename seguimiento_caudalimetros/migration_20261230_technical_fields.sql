-- Campos técnicos adicionales del seguimiento de caudalímetros.
-- Migración aditiva e idempotente; no altera ni elimina revisiones existentes.
begin;

alter table public.caudalimetro_revisiones
    add column if not exists transducer_installation text
        check (transducer_installation in ('V', 'Z')),
    add column if not exists transducer_model text,
    add column if not exists ultrasonic_delta numeric;

-- Actualiza la caché del API de Supabase.
notify pgrst, 'reload schema';

commit;
