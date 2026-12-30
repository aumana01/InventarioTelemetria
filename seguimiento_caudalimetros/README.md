# Seguimiento de Caudalímetros

Aplicación Streamlit para control técnico e historial de caudalímetros del AyA.

## Arquitectura actual

La aplicación soporta dos fuentes para el inventario de caudalímetros:

- **Supabase**: recomendada para Streamlit Community Cloud.
- **SQL Server**: para ejecución dentro de la red AyA.

En Streamlit Cloud ya no es necesario instalar el ODBC de SQL Server ni exponer el servidor institucional.

```text
SQL Server AyA
AYA.MSG_Medidores_de_Caudal
        |
        |  sincronizar_caudalimetros.py
        |  (se ejecuta dentro de la red AyA)
        v
Supabase
  ├── caudalimetros
  ├── caudalimetro_revisiones
  └── caudalimetros-graficos
        |
        v
Streamlit Cloud
```

La geodatabase continúa siendo la fuente maestra. Supabase mantiene una copia operacional de solo lectura para que el aplicativo publicado pueda funcionar fuera de la red institucional.

## Funcionalidad

- Lee todos los atributos de `AYA.MSG_Medidores_de_Caudal`, excluyendo `SHAPE`.
- Obtiene `SHAPE.STX` / `SHAPE.STY` y transforma CRTM05 EPSG:5367 a WGS84 EPSG:4326.
- Sincroniza el inventario a `public.caudalimetros` mediante UPSERT.
- Presenta mapa y atributos de geodatabase en modo solo lectura.
- Registra revisiones históricas en Supabase sin modificar la geodatabase.
- Controla rectificación simultánea, calidad de medición y seguimiento histórico.
- Incorpora secciones de mantenimiento con semáforos automáticos por vencimiento (1, 6 y 12 meses).
- Controla como pendientes de reparación/mantenimiento la visualización en Perspective, Vision Client CCO, Vision Client SCADA vr2 y la descarga desde el módulo de reportes.
- Controla reparaciones pendientes con semáforo verde/rojo para señal, calibración, energía, cableado, visualización de datos, repuestos y sustituciones.
- Registra generalidades por tipo de equipo: ultrasónico, electromagnético, canal abierto e inserción.
- Material de tubería mediante catálogo (PEAD, PVC, HD, HF, Acero, Asbesto, PEX, Concreto), conservando valores históricos existentes.
- Circunferencia en ultrasónicos y electromagnéticos; espesor de pared, instalación V/Z, modelo y serie de transductores y Delta con signo en ultrasónicos; factor de calibración en electromagnéticos. El activo se consulta del atributo NIS de la geodatabase sin volver a digitarlo; los registros históricos que no contienen NIS conservan la compatibilidad con los alias anteriores.
- Los campos técnicos se guardan en las revisiones, se precargan desde la última ficha, se pueden editar en el historial y se incluyen en el Dashboard y su exportación CSV.
- Permite cargar un HTML comparativo manual y almacenarlo en un bucket privado de Supabase.
- Para SharePoint, el agente extrae únicamente las trazas, layout y configuración de Plotly, las comprime como JSON gzip y evita almacenar Plotly.js repetidamente.
- Plotly.js 3.0.1 se instala una sola vez con la aplicación mediante `plotly==6.0.1`.
- Permite guardar un vínculo original de Microsoft List / SharePoint y extraer el ID del adjunto cuando el URL contiene `/Attachments/{id}/archivo.html`.
- Los vínculos de SharePoint quedan pendientes de sincronización local; un script abre Microsoft Edge con la sesión normal del usuario, extrae el HTML real y lo copia a Supabase.
- **Medición Puntual Comparativa** admite dos rutas excluyentes: medición puntual con caudal en L/s y observaciones, o medición temporal con gráfico HTML / enlace SharePoint. La ubicación WGS84 del punto es opcional en la primera modalidad.
- Muestra el HTML directamente dentro de la ficha mediante un iframe `sandbox`.
- No requiere Microsoft Entra/App Registration para sincronizar adjuntos SharePoint: usa una sesión local persistente de Microsoft Edge.
- Incluye diagnóstico separado para SQL, inventario Supabase, revisiones Supabase y Microsoft List.

## 1. Preparar Supabase

Abra **Supabase → SQL Editor** y ejecute el archivo:

`supabase_schema.sql`

Esto crea:

- `public.caudalimetros`: copia operacional del inventario;
- `public.caudalimetro_revisiones`: historial de revisiones;
- índice de sincronización;
- índice de revisiones por equipo y fecha;
- bucket privado `caudalimetros-graficos`.

Si ya había ejecutado una versión anterior de `supabase_schema.sql`, puede ejecutar nuevamente el archivo completo. Las instrucciones usan `create table if not exists`.

Si la instalación ya existe y únicamente desea incorporar el nuevo módulo de mantenimiento, ejecute:

`migration_20261005_maintenance_tracking.sql`

Esta migración agrega únicamente columnas nuevas y conserva los registros históricos existentes. Los semáforos no se almacenan como colores: se calculan en tiempo real a partir de las fechas y estados registrados.

Si ya ejecutó esa migración y desea incorporar los ajustes posteriores de aplicabilidad, limpieza de sensor/panel solar y número de serie del equipo, ejecute además:

`migration_20261005_maintenance_tracking_v2.sql`

Los controles de Perspective, Vision Client y reportes se presentan dentro de **Aspectos de reparación o mantenimiento**.

Si ya utilizó la versión anterior de esos controles, ejecute además:

`migration_20261005_data_checks_as_repairs.sql`

Esta migración los convierte a pendientes de corrección con semáforo verde/rojo. Un valor histórico **No** se convierte en **Pendiente** y un valor **Sí** se convierte en **Sin pendiente**. Las columnas antiguas de fecha se conservan únicamente como histórico y dejan de mostrarse en la aplicación.

Para activar las dos modalidades de **Medición Puntual Comparativa** en una instalación existente, ejecute en Supabase SQL Editor:

`migration_20261016_puntual_temporal.sql`

Agrega `measurement_method`, `point_flow_lps` y `point_observations` a las revisiones. Permite caudales de cero o mayores y conserva el historial anterior sin recodificar las mediciones originales.

Para activar el almacenamiento optimizado de gráficos SharePoint, ejecute también:

`migration_20261005_compact_plotly_storage.sql`

El agente versión 1.2.0 detecta automáticamente revisiones SharePoint que todavía estén en formato HTML, vuelve a leer el vínculo original, genera un `.plotly.json.gz`, actualiza la revisión y elimina el archivo HTML anterior del bucket después de confirmar la nueva copia. Los HTML manuales se mantienen compatibles como formato legado.

La aplicación usa una `service_role_key` únicamente del lado servidor. No debe colocarse en código fuente, HTML o JavaScript.

### Campos técnicos adicionales (30/12/2026)

En instalaciones existentes, abra Supabase → SQL Editor y ejecute
`migration_20261230_technical_fields.sql`. Agrega únicamente tres columnas
opcionales: `transducer_installation`, `transducer_model` y `ultrasonic_delta`.
Los demás datos solicitados ya tienen columnas en el esquema. La migración
no cambia las revisiones existentes. Si todavía no se ejecuta, los tres nuevos
campos permanecen deshabilitados en el formulario y se conserva el guardado
de las demás columnas, sin enviar campos inexistentes a Supabase.

### Otro N.º de activo en la revisión

Ejecute `migration_20261230_other_asset.sql` en Supabase → SQL Editor para
habilitar la columna opcional `other_asset_number`. El formulario conserva
NIS de geodatabase como campo de solo lectura y permite registrar otro número
de activo detectado en campo. Si difiere de NIS (o NIS está vacío), advierte que
debe actualizarse el N.º de activo de la geodatabase. No escribe en SQL.
La discrepancia aparece en ficha, historial, Dashboard y CSV; el filtro
"Actualización de activo en geodatabase" permite localizar pendientes. Cuando
el NIS sincronizado coincide con el otro activo, el pendiente del Dashboard
se resuelve sin alterar la evidencia histórica. La nueva revisión no arrastra
una discrepancia ya resuelta. Si la migración aún no se ejecuta, el resto del
formulario puede seguir guardándose.

### Distancia de transductores opcional

Ejecute `migration_20261230_optional_transducer_distance.sql` en Supabase para
permitir distancia de transductores sin registrar (NULL) o cero. Las distancias
negativas siguen sin permitirse y se conservan las validaciones existentes de
circunferencia y espesor. La migración no cambia las revisiones guardadas.

## 2. Secrets para Streamlit Cloud

En **Streamlit Community Cloud → App → Settings → Secrets** use, como mínimo:

```toml
[app]
demo_mode = false
data_source = "supabase"
password = ""

[supabase]
url = "https://TU-PROYECTO.supabase.co"
service_role_key = "TU_SERVICE_ROLE_KEY"
table = "caudalimetro_revisiones"
meters_table = "caudalimetros"
bucket = "caudalimetros-graficos"
```

Puede mantener también la sección `[sql]`, pero **Streamlit Cloud no la utiliza cuando `data_source = "supabase"`**.

## 3. Sincronizar SQL AyA → Supabase

La primera sincronización debe ejecutarse desde una computadora que:

1. esté dentro de la red AyA o tenga acceso válido al servidor SQL;
2. tenga instalado el ODBC utilizado por SQL Server;
3. tenga Python y las dependencias del proyecto;
4. tenga configuradas tanto las credenciales SQL como las de Supabase.

En el `.streamlit/secrets.toml` de esa computadora:

```toml
[app]
demo_mode = false
data_source = "sql"
password = ""

[sql]
server = "SERVIDOR_SQL_INTERNO"
database = "GIS_RME"
username = "USUARIO_SQL"
password = "CONTRASENA_SQL"
driver = "auto"
schema = "AYA"
table = "MSG_Medidores_de_Caudal"
key_field = "Código_Caudalimetro"

[supabase]
url = "https://TU-PROYECTO.supabase.co"
service_role_key = "TU_SERVICE_ROLE_KEY"
table = "caudalimetro_revisiones"
meters_table = "caudalimetros"
bucket = "caudalimetros-graficos"
```

Luego ejecute:

```cmd
cd seguimiento_caudalimetros
python sincronizar_caudalimetros.py
```

El proceso:

1. consulta la geodatabase;
2. transforma CRTM05 a WGS84;
3. detecta la clave del caudalímetro;
4. guarda todos los atributos en JSON;
5. ejecuta UPSERT en `public.caudalimetros`.

La sincronización no modifica SQL Server y no elimina registros de Supabase que hayan desaparecido de SQL.

Después de sincronizar, en Streamlit Cloud pulse **Actualizar datos**.

## 4. Ejecución local directa contra SQL

Dentro de la red AyA puede hacer que Streamlit consulte directamente SQL:

```toml
[app]
data_source = "sql"
demo_mode = false
```

Ejecute:

```cmd
streamlit run app.py
```

En este modo sí se requiere un driver ODBC de Microsoft para SQL Server instalado
en el equipo que ejecuta Python (preferentemente 18 o 17). Con `driver = "auto"`,
el aplicativo detecta los drivers registrados y selecciona uno disponible. Una
versión configurada explícitamente se prioriza si está instalada; si no puede
cargarse, se prueba otra versión de Microsoft disponible. No se reintentan errores
de credenciales, red ni certificados con otros drivers.

Para consultar los controladores instalados en el equipo:

```bash
python -c "import pyodbc; print(pyodbc.drivers())"
```

Si no aparece ningún driver Microsoft ODBC para SQL Server, debe instalarlo en
ese equipo. Instalar `pyodbc` con pip no instala el controlador de Microsoft.
En Streamlit Cloud, mantenga `data_source = "supabase"`: la ausencia de ODBC
en el servidor web no impide consultar un inventario Supabase sincronizado.
El diagnóstico distingue la disponibilidad del controlador local de la prueba
real de conexión SQL a través de la red AyA. Un error HYT00/HYT01 indica que
la conexión no se completó dentro del tiempo de espera; compruebe la red,
servidor/instancia, puerto y firewall desde el equipo que ejecuta Python.

Los activos identificados por nombre o sistema se conservan en el selector,
las fichas y el Dashboard incluso si no tienen coordenadas WGS84 válidas.
Solo se dibujan en el mapa los activos cuya ubicación es válida. En la vista
**Diagnóstico → Verificación del inventario recibido** se pueden buscar equipos
en la fuente activa y distinguir los registros sin ubicación de los que no
están presentes en la copia consultada. Si faltan en Supabase, verifique la
sincronización desde la red AyA.

## 5. Valores de data_source

```toml
data_source = "supabase"
```

Usa `public.caudalimetros`. Es la opción recomendada para Streamlit Cloud.

```toml
data_source = "sql"
```

Consulta directamente `AYA.MSG_Medidores_de_Caudal`. Úselo dentro de la red AyA.

```toml
data_source = "auto"
```

Usa Supabase si está configurado y, en caso contrario, SQL.

## 6. Microsoft List / SharePoint

La aplicación web guarda el vínculo del adjunto y utiliza Supabase como punto de intercambio con un **agente externo de sincronización**.

El usuario de Streamlit no ejecuta comandos. El flujo es:

```text
Streamlit
   ↓
guarda vínculo SharePoint en Supabase
   ↓
Agente SharePoint externo
   ↓
lee el HTML con una sesión Microsoft 365 válida
   ↓
copia el HTML al bucket privado de Supabase
   ↓
Streamlit muestra el gráfico
```

Mientras `graph_storage_path` esté vacío, la ficha muestra **Pendiente de importación automática**. Cuando el agente termina, la ficha muestra **Sincronizado** y renderiza el HTML desde Supabase.

El agente está preparado de forma autocontenida en la carpeta `/agente_sharepoint`, con sus propias dependencias, configuración y scripts de instalación para Windows. Está diseñado para vivir en un repositorio independiente y comunicarse con este aplicativo únicamente por Supabase.

No requiere Microsoft Entra App Registration, `client_id`, `client_secret`, Power Automate ni Microsoft Graph.


## 7. Instalación local

Desde esta carpeta:

```cmd
python -m venv .venv
.venv\Scripts\activate
python -m pip install -r requirements.txt
streamlit run app.py
```

## 8. Modo demo

Para probar la interfaz sin SQL ni Supabase:

```cmd
set APP_DEMO_MODE=true
streamlit run app.py
```

## 9. Pruebas

```bash
PYTHONPATH=. pytest -q
```

GitHub Actions:

- compila `app.py`, el sincronizador, módulos y pruebas;
- ejecuta pruebas unitarias;
- inicia Streamlit en modo demo;
- consulta `/_stcore/health`.

## 10. Dashboard de seguimiento

En **Vista → Dashboard** se consulta el inventario completo, sin seleccionar un equipo individual.

- **Estado actual**: usa la última revisión global de cada equipo y agrega los equipos sin revisión. Primero se determina la última revisión y después se filtran las fechas, evitando presentar pendientes antiguos ya corregidos como si fueran actuales.
- **Historial**: consulta todas las revisiones, con paginación de Supabase para superar el límite habitual de 500 registros. Los equipos sin revisión no tienen registros históricos.
- **Resumen por equipo**: una fila por equipo/revisión, con cantidad y descripción de pendientes.
- **Detalle por aspecto**: una fila por control de mantenimiento, reparación o control general; incluye fecha y vencimiento cuando corresponda.

Los filtros incluyen sistema, tipo, semáforo, estado, calidad, rectificación, responsable, estado del inventario, disponibilidad del gráfico, código de equipo y búsqueda por código/nombre/serie/observaciones. En detalle también se puede filtrar por categoría y aspecto, incluyendo Software / Firmware.

El filtro especializado **Solo casos pendientes del Área de Telemetría** permite seleccionar uno o más de estos aspectos: **Señal**, **Visualización en Perspective**, **Vision Client CCO**, **Vision Client SCADA vr2** y **Descarga módulo de reportes**. Solamente considera registros marcados en rojo/pendiente. En la tabla de resumen aparecen los equipos o revisiones que tengan al menos uno de esos pendientes, con cantidad y detalle específico. En la tabla de detalle se muestran exclusivamente los aspectos pendientes seleccionados. Respeta los filtros generales y el alcance Estado actual / Historial, sin mezclar revisiones del mismo equipo. El semáforo general sigue reflejando todas las condiciones del caudalímetro, no solamente Telemetría.

Los períodos disponibles son última semana (7 fechas, incluida hoy), mes, 2 meses, trimestre y año móviles, fecha específica y rango personalizado. Los meses se calculan como meses calendario. Se pueden aplicar sobre fecha de revisión o último mantenimiento; en detalle también sobre fecha del aspecto y vencimiento. Los límites son inclusivos y las fechas de revisión se convierten a **America/Costa_Rica**. La opción **Incluir registros sin fecha** mantiene los equipos sin revisión o aspectos sin fecha dentro de un período seleccionado.

Las reglas de mantenimiento y reparación son las mismas que en la ficha. Calidad Excelente/Buena es verde; Regular/Mala/sin dato es roja. La rectificación sin realizar es roja. Un equipo sin revisión aparece rojo. El resumen es rojo cuando cualquier aspecto es rojo; los aspectos no aplicables se muestran grises en detalle. Los vencimientos se evalúan al día actual, incluso al consultar registros históricos. El estado del gráfico es un filtro informativo y no cambia el semáforo.

La tabla conserva los colores de las filas, permite ordenar columnas y descargar los resultados filtrados en CSV compatible con Excel. Los contadores corresponden al resultado filtrado: en detalle cuentan aspectos y en historial pueden incluir varias revisiones de un mismo equipo.

**Actualizar datos** recarga el inventario y las revisiones. Las revisiones tienen una caché de 60 segundos, invalidada al guardar, editar o eliminar una revisión desde la aplicación. El Dashboard es de consulta y **no requiere una nueva migración de Supabase**.

## Exportación de resultados

El Dashboard permite descargar los resultados filtrados en CSV, sin necesidad de servicios externos de correo. Se retiró el módulo de generación y envío de reportes por correo de la interfaz. Los registros de auditoría de envíos anteriores, si existen en Supabase, no se eliminan.

## Seguridad

- No se escriben cambios en la geodatabase.
- SQL Server no necesita quedar expuesto a Internet.
- Los secretos quedan fuera del repositorio.
- Los HTML externos se muestran dentro de un iframe con `sandbox`.
- El bucket de gráficos es privado.
- La `service_role_key` permanece únicamente del lado servidor.
- Puede habilitarse una contraseña básica mediante `[app].password`.
