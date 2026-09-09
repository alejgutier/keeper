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

Las dependencias deben ser instaladas por TI o desde el repositorio corporativo autorizado.
Keeper no descarga ni instala componentes por cuenta propia.

## Inicio controlado

Desde una consola normal ubicada en la carpeta del proyecto:

```text
python run_keeper.py
```

Keeper inicia buscando los DSN ODBC de Impala instalados en Windows. Excluye perfiles cuyo nombre
o controlador contenga `sample`, prioriza `impala-virtual-prd` y, si no existe, selecciona otro DSN
de Impala disponible. El encabezado permite cambiar entre los DSN detectados sin abrir la
configuracion. La primera sincronizacion se ejecuta en segundo plano para el usuario de la
sesion del PC. Si Impala no responde, Keeper conserva el ultimo snapshot local valido, pero no
ejecuta mantenimiento hasta recuperar la conexion.

## Compilación asistida con Nuitka

El asistente es un archivo Python transparente. No ejecuta BAT ni PowerShell, no descarga
componentes y no solicita permisos administrativos. Requiere que TI haya provisionado las
dependencias y Microsoft Visual C++ Build Tools en el equipo de compilación.

Primero, TI puede instalar las dependencias desde su repositorio corporativo autorizado:

```text
python -m pip install -r requirements-compilacion.txt
```

Luego ejecute desde una consola normal abierta en la carpeta de Keeper:

```text
python compilar_keeper.py
```

El asistente solicitará versión, fecha de producción, empresa y tipo de salida. La opción
predeterminada genera una carpeta portable porque facilita diagnosticar dependencias; después de
validarla puede elegir la opción de un solo `Keeper.exe`. Cada compilación se guarda en una carpeta
nueva dentro de `dist`, junto con un reporte de Nuitka y `compilacion.log.txt`.

El comando opcional `python compilar_keeper.py --check` comprueba el equipo sin compilar. Keeper
exige CPython 3.9.12 de 64 bits y usa MSVC instalado por la empresa para evitar descargas de
compiladores durante el proceso.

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
- backup transitorio solo durante el corte, rollback y recuperacion de recreaciones
  interrumpidas; por defecto la copia anterior se elimina apenas la productiva queda validada;
- una única sesión ODBC reutilizable por trabajo evita reconectar para cada `SHOW`, validación o
  sentencia; las verificaciones de candados usan una conexión independiente por seguridad;
- bloqueo distribuido por tabla mediante un artefacto mínimo en Impala: dos equipos no pueden
  recrear simultáneamente la misma tabla y compute/owner/depuración rechazan una tabla bloqueada;
  el candado renueva un lease cada 10 minutos y se considera vencido después de 30 minutos sin
  señal. Keeper solo retira automáticamente un candado huérfano cuando dos lecturas confirman al
  mismo propietario y no existen temporales, backups ni cuarentenas de aquella recreación;
- cola de trabajos con máximo global y límites separados para recreaciones, estadísticas y
  operaciones livianas; pausa, cancelación real de pendientes o activos y reintento exclusivo de
  fallidos sin bloquear la navegación;
- una cancelación activa solicita `cursor.cancel()` al ODBC y detiene nuevas etapas; si era una
  recreación, conserva la original y deja la copia parcial disponible solo para recuperación manual;
- vista previa de recreación con estrategia prevista por tabla, volumen de origen, pico de espacio
  temporal, calidad elegida y concurrencia efectiva antes de confirmar;
- timeline adaptativo con las etapas reales de recreación, estadísticas, depuración, cambio de dueño, sincronización y recuperación; progreso por tabla y progreso general;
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
- splash y bandeja del sistema con accesos a los recordatorios activos.

## Validacion minima

Despues de escribir cada archivo, guarde y verifique que el editor no reporte errores de sintaxis.
Antes de usar tablas productivas deben validarse permisos, DSN, esquema de la tabla central,
tablas externas/administradas, particionadas/no particionadas, recuperacion ante caidas y controles
de calidad con datos desechables.

Nunca introduzca credenciales directamente en el codigo. Keeper utiliza la identidad configurada
en el DSN corporativo y almacena sus datos locales en `%LOCALAPPDATA%\Keeper`.
