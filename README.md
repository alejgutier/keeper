# Keeper — codigo fuente limpio

Keeper es una aplicacion de escritorio para consultar y mantener tablas Apache Impala. Esta
carpeta contiene solamente el codigo Python, el recurso visual y la lista de dependencias de
ejecucion. No incluye instaladores, recuperadores, archivos cifrados ni mecanismos de extraccion.

## Estructura unica de produccion

Esta es la unica copia vigente de Keeper. Para ejecutarla en el equipo corporativo deben
conservarse exactamente:

1. `run_keeper.py`
2. `requirements-windows.txt`
3. `src/keeper_app/` completo
4. `src/keeper_engine/` completo

`README.md` es documentacion; no es necesario para iniciar la aplicacion mediante
`run_keeper.py`.

Para compilar un ejecutable tambien deben conservarse:

5. `compilar_keeper.py`
6. `requirements-compilacion.txt`

La carpeta no incluye otra copia anidada de Keeper, pruebas, instaladores, archivos BAT,
PowerShell, paquetes codificados ni herramientas de recuperacion. Esos elementos no participan
en la ejecucion ni en la compilacion asistida de esta version.

## Requisitos

- Windows de 64 bits.
- Python 3.9.12 de 64 bits.
- PySide6 Essentials 6.8.3.
- pyodbc y el controlador ODBC de Impala aprobado por la empresa.
- PyInstaller 6.22.2 y Pillow 11.3.0 solamente para generar el ejecutable.

Las dependencias deben instalarse desde el repositorio corporativo autorizado. Keeper y su
asistente de compilacion no descargan ni instalan componentes por cuenta propia.

## Inicio controlado

Desde una consola normal ubicada en la carpeta del proyecto:

```text
python run_keeper.py
```

Keeper inicia buscando los DSN ODBC de Impala instalados en Windows. Excluye perfiles cuyo nombre
o controlador contenga `sample`, prioriza `impala-virtual-prd` y, si no existe, solo selecciona
automáticamente una alternativa cuando es la única disponible. Si encuentra varios DSN alternativos,
Keeper exige que el usuario elija uno explícitamente y no inicia una sincronización hasta entonces.
La barra lateral permite cambiar el usuario y el DSN detectado sin abrir
la configuracion. La primera sincronizacion se ejecuta en segundo plano para el usuario de la
sesion del PC. Si Impala no responde, Keeper conserva el ultimo snapshot local valido, pero no
ejecuta mantenimiento hasta recuperar la conexion.

## Zona temporal de recreacion

Keeper mantiene el nombre productivo en su base original y separa los objetos internos de cada
recreacion en una base temporal. La barra lateral muestra **Zona temporal** justo debajo de
**DSN ODBC**, para cambiarla sin abrir otra ventana; el mismo valor tambien se encuentra en
**Configuracion > Impala**. Su valor predeterminado es `proceso`. Si el usuario borra el contenido
o lo deja en blanco, Keeper restablece y utiliza `proceso` automaticamente.

Ejemplo para `proceso_riesgos.mi_tabla`:

```text
Productiva:          proceso_riesgos.mi_tabla
Candidata:           proceso.__keeper_new_mi_tabla_<trabajo>
Backup transitorio:  proceso.__keeper_bak_mi_tabla_<trabajo>
Cuarentena:          proceso.__keeper_bad_mi_tabla_<trabajo>
Resultado final:     proceso_riesgos.mi_tabla
```

La base temporal debe existir previamente y el usuario del DSN debe tener en ella los permisos
de catalogo y almacenamiento requeridos. Keeper no crea bases de datos. Antes de registrar o
ejecutar la recreacion comprueba que la zona temporal sea visible; si no lo es, detiene el trabajo
sin modificar la tabla productiva. Durante el intercambio usa nombres totalmente calificados y el
diario conserva las dos bases, de modo que una recuperacion puede observar y reanudar el estado
correcto despues de una desconexion. Los trabajos antiguos ya pausados conservan las rutas que
tenian registradas; un cambio de zona se aplica solamente a las recreaciones nuevas. Para evitar
que un lote cambie de ubicacion a mitad del proceso, el campo queda bloqueado mientras existen
trabajos activos o pendientes.

## Compilación asistida con PyInstaller

El asistente es un archivo Python transparente. No ejecuta BAT ni PowerShell, no descarga
componentes, no solicita permisos administrativos y nunca abre el ejecutable generado. No
requiere Microsoft Visual C++ Build Tools.

Una sola vez, instale las dependencias con Python 3.9.12 desde el repositorio autorizado:

```text
python -m pip install -r requirements-compilacion.txt
```

Luego ejecute desde una consola normal abierta en la carpeta de Keeper:

```text
python compilar_keeper.py
```

El asistente solicitará únicamente versión y fecha de producción. Siempre empaqueta en
modo `--onefile --windowed --noupx`. La entrega queda dentro de una carpeta nueva en `dist` y esa
carpeta contiene **solamente `Keeper.exe`**. El registro técnico queda separado en `build/logs`,
por lo que no forma parte de la entrega.

El comando opcional `python compilar_keeper.py --check` comprueba el equipo sin compilar. El
asistente exige CPython 3.9.12 de 64 bits, valida la cabecera PE, el tamaño y el SHA-256 del
resultado, y no ejecuta `Keeper.exe` al terminar.

Si el antivirus corporativo conserva temporalmente bloqueado algún archivo de trabajo, el
asistente puede dejar una carpeta `build/keeper-pyinstaller-*` y mostrar su ruta como advertencia.
Esto no invalida ni elimina el `Keeper.exe` que ya fue validado y publicado en `dist`.

`--onefile` significa que el archivo entregable es uno solo. Al abrirlo, PyInstaller extrae sus
componentes de forma temporal en una carpeta `%TEMP%\_MEI...` y los elimina al cerrar; no aparece
un ZIP para el usuario ni se requiere ejecutar un segundo archivo. El splash propio de Keeper se
muestra desde la aplicacion y conserva la versión y fecha indicadas al compilar.

## Funciones conservadas

- usuario inicial tomado de la sesion del PC, filtro SQL seguro y opcion para consultar otro usuario;
- autodescubrimiento y selector del DSN ODBC, con snapshots separados por usuario;
- snapshot local SQLite y conciliacion con las dos cargas diarias de la tabla central;
- continuidad local cuando Impala o la carga central no estan disponibles;
- compute stats completo e incremental para particiones pendientes;
- cambio de propietario;
- depuracion mediante `DROP TABLE ... PURGE` con confirmacion reforzada;
- recreacion seleccionable **Automática**, **Completa** o **Por particiones** desde el mismo
  diálogo; la estrategia automática usa checkpoints desde 20 GB o 64 particiones, mientras
  que las tablas sin particiones siempre usan la ruta completa compatible;
- en la ruta completa de tablas particionadas se usa `PARTITION (...)` dinámico y las claves
  de partición quedan al final del `SELECT` en el orden declarado por Impala;
- en la ruta por particiones cada `INSERT OVERWRITE ... PARTITION (...)` es idempotente y las
  validaciones rápidas se agrupan en lotes adaptativos de hasta 2 GB/32 particiones; esto reduce
  viajes ODBC conservando checkpoints SQLite y reintentos sin filas duplicadas;
- una validacion estricta de la candidata antes del intercambio y una verificacion rapida
  de la productiva despues del renombre, evitando recorridos completos duplicados;
- cambio de propietario condicional: Keeper omite `ALTER OWNER` cuando la tabla final ya conserva
  el propietario y tipo correctos;
- candidata, backup transitorio y cuarentena alojados en la zona temporal configurada; el backup
  solo existe durante el corte, rollback o recuperacion y se elimina apenas la productiva queda
  validada, mientras el nombre final permanece siempre en la base productiva original;
- una única sesión ODBC reutilizable por trabajo evita reconectar para cada `SHOW`, validación o
  sentencia; las verificaciones de candados usan una conexión independiente por seguridad;
- bloqueo distribuido por tabla mediante un artefacto mínimo en Impala: dos equipos no pueden
  recrear simultáneamente la misma tabla y compute/owner/depuración rechazan una tabla bloqueada;
  el candado renueva un lease cada 10 minutos y se considera vencido después de 30 minutos sin
  señal. La creación atómica confirma la propiedad incluso si el ODBC presenta las propiedades
  con otro formato; Keeper también reconoce y libera de inmediato un candado de este equipo cuyo
  trabajo ya terminó, siempre que no existan temporales, backups ni cuarentenas;
- cola de trabajos con máximo global y límites separados para recreaciones, estadísticas y
  operaciones livianas; pausa, cancelación real de pendientes o activos y reintento exclusivo de
  fallidos sin bloquear la navegación;
- una cancelación activa solicita `cursor.cancel()` al ODBC y detiene nuevas etapas; si era una
  recreación, conserva la original y deja la copia parcial disponible solo para recuperación manual;
- vista previa de recreación con estrategia prevista por tabla, volumen de origen, pico de espacio
  temporal, calidad elegida y concurrencia efectiva antes de confirmar;
- timeline adaptativo con las etapas reales de recreación, estadísticas, depuración, cambio de dueño, sincronización y recuperación; progreso por tabla, progreso general y tiempo transcurrido en vivo;
- historial auditable con duración total acumulada por trabajo, incluida la continuidad después de una recuperación;
- terminal alineada y filtrable por nivel, busqueda, SQL/detalles opcionales, copia y descarga;
- modo de terminal a pantalla completa mediante el boton **Expandir** o `F11`, restaurable con
  el mismo boton, `F11` o `Esc`;
- historial filtrable por usuario, equipo, operacion, resultado, tabla y fechas, detalle de log
  expandible y exportacion de auditoria en CSV o JSON;
- recordatorios por umbral automático, día semanal, fecha específica o semana del mes, con
  acciones para abrir riesgos, posponer una hora o silenciar el resto del día;
- actualizaciones automáticas del catálogo a las 10:00 y 15:00 de forma predeterminada, con
  horarios editables por el usuario y reintento cuando la carga central todavía no está lista;
- ventana de riesgo configurable y tarjetas de volumen total y volumen seleccionado;
- lenguaje visual único de Keeper: superficie operativa clara con navegación, inspector y
  terminal oscuros de alto contraste, independiente del tema administrado de Windows;
- splash y bandeja del sistema con accesos a los recordatorios activos.

## Validacion minima

Despues de escribir cada archivo, guarde y verifique que el editor no reporte errores de sintaxis.
Antes de usar tablas productivas deben validarse permisos, DSN, esquema de la tabla central,
tablas externas/administradas, particionadas/no particionadas, recuperacion ante caidas y controles
de calidad con datos desechables.

Nunca introduzca credenciales directamente en el codigo. Keeper utiliza la identidad configurada
en el DSN corporativo y almacena sus datos locales en `%LOCALAPPDATA%\Keeper`.
