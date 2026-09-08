# Keeper — codigo fuente limpio

Keeper es una aplicacion de escritorio para consultar y mantener tablas Apache Impala. Esta
carpeta contiene solamente el codigo Python, el recurso visual y la lista de dependencias de
ejecucion. No incluye instaladores, recuperadores, archivos cifrados ni mecanismos de extraccion.

## Archivos que deben reconstruirse

Para ejecutar Keeper en el equipo corporativo deben conservarse exactamente:

1. `run_keeper.py`
2. `requirements-windows.txt`
3. `src/keeper_app/` completo
4. `src/keeper_engine/` completo

`README.md` y `pyproject.toml` son documentacion y metadatos; no son necesarios para iniciar la
aplicacion mediante `run_keeper.py`.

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

Keeper inicia en modo local de solo lectura, sin filas ficticias, sin conexion a Impala y sin
ejecutar operaciones. Si existe un snapshot local anterior puede consultarse, pero las acciones
permanecen bloqueadas. El DSN y la tabla central comienzan vacios y deben configurarse dentro de la
aplicacion. El modo real
solo debe habilitarse despues de probarlo con tablas de laboratorio y obtener la aprobacion
correspondiente.

## Funciones conservadas

- usuario inicial tomado de la sesion del PC y selector de otro usuario visible;
- snapshot local SQLite y conciliacion con las dos cargas diarias de la tabla central;
- continuidad local cuando Impala o la carga central no estan disponibles;
- compute stats completo e incremental para particiones pendientes;
- cambio de propietario;
- depuracion mediante `DROP TABLE ... PURGE` con confirmacion reforzada;
- recreacion de tablas particionadas y no particionadas;
- controles de calidad antes y despues del intercambio de nombres;
- backup, rollback y recuperacion de recreaciones interrumpidas;
- terminal operativa, historial, recordatorios, splash y bandeja del sistema.

## Validacion minima

Despues de escribir cada archivo, guarde y verifique que el editor no reporte errores de sintaxis.
Inicie primero el modo local. Antes de activar Impala deben validarse permisos, DSN, esquema
de la tabla central, tablas particionadas y no particionadas, recuperacion ante caidas y controles
de calidad con datos desechables.

Nunca introduzca credenciales directamente en el codigo. Keeper utiliza la identidad configurada
en el DSN corporativo y almacena sus datos locales en `%LOCALAPPDATA%\Keeper`.
