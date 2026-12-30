begin;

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

notify pgrst, 'reload schema';

commit;
