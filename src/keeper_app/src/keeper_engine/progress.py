from __future__ import annotations

from typing import Dict, Tuple


TimelineStages = Tuple[str, ...]


# One shared contract keeps the engine, queue and UI in agreement.  Keys are
# deliberately UI-neutral strings because queued operations distinguish the two
# statistics modes while the engine records both under ``compute_stats``.
TIMELINE_STAGES: Dict[str, TimelineStages] = {
    "recreate": (
        "Estructura",
        "Permisos",
        "Temporal",
        "Copia",
        "Calidad",
        "Intercambio",
        "Verificación",
        "Cierre",
    ),
    "stats_full": (
        "Inspección",
        "Cálculo",
        "Confirmación",
    ),
    "stats_incremental": (
        "Inspección",
        "Particiones",
        "Cálculo",
        "Confirmación",
    ),
    "purge": (
        "Validación",
        "Drop purge",
        "Confirmación",
    ),
    "change_owner": (
        "Validación",
        "Alter owner",
        "Confirmación",
    ),
    "catalog_sync": (
        "Conexión",
        "Consulta",
        "Conciliación",
        "Snapshot",
    ),
    "backup_cleanup": (
        "Estado seguro",
        "Eliminar backup",
        "Confirmación",
    ),
}


TIMELINE_TITLES = {
    "recreate": "Recreación",
    "stats_full": "Stats completo",
    "stats_incremental": "Stats incremental",
    "purge": "Depuración",
    "change_owner": "Cambio de dueño",
    "catalog_sync": "Sincronización",
    "backup_cleanup": "Limpieza de backup",
}


def timeline_stages(operation: str) -> TimelineStages:
    """Return the real ordered stages for an operation, or no stages."""

    return TIMELINE_STAGES.get(str(operation or "").strip(), ())


def timeline_stage_total(operation: str) -> int:
    return len(timeline_stages(operation))


def timeline_title(operation: str) -> str:
    return TIMELINE_TITLES.get(str(operation or "").strip(), "Ejecución")
