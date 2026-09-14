from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Optional

from keeper_engine import CatalogEntry

from .config import AutomaticRecreationCandidate, AutomaticRecreationSettings


@dataclass(frozen=True)
class AutomaticRecreationDecision:
    """Pure scheduling result for one starred table.

    ``rearm`` is deliberately separate from ``due``. Threshold rules fire once
    per table lifecycle and become eligible again only after the catalog reports
    an age below the configured threshold.
    """

    due: bool = False
    slot: str = ""
    rearm: bool = False
    description: str = ""


@dataclass(frozen=True)
class AutomaticMaintenanceWindow:
    open: bool
    next_open: Optional[datetime] = None
    description: str = ""


def automatic_maintenance_window(
    settings: AutomaticRecreationSettings,
    now: datetime,
) -> AutomaticMaintenanceWindow:
    """Return the current and next executable maintenance interval.

    For windows that cross midnight, the selected weekday belongs to the day
    on which the interval starts. Equal start/end times represent a full day.
    """

    if not settings.maintenance_window_enabled:
        return AutomaticMaintenanceWindow(True, description="Sin restricción horaria")
    start = time.fromisoformat(settings.maintenance_window_start)
    end = time.fromisoformat(settings.maintenance_window_end)
    allowed_days = set(settings.maintenance_weekdays)
    intervals = []
    for offset in range(-1, 9):
        interval_day = now.date() + timedelta(days=offset)
        if interval_day.weekday() not in allowed_days:
            continue
        interval_start = datetime.combine(interval_day, start)
        interval_end = datetime.combine(interval_day, end)
        if end <= start:
            interval_end += timedelta(days=1)
        intervals.append((interval_start, interval_end))
    for interval_start, interval_end in intervals:
        if interval_start <= now < interval_end:
            return AutomaticMaintenanceWindow(
                True,
                next_open=interval_start,
                description="Ventana abierta hasta {}".format(
                    interval_end.strftime("%d/%m %H:%M")
                ),
            )
    future = [interval_start for interval_start, _ in intervals if interval_start > now]
    next_open = min(future) if future else None
    return AutomaticMaintenanceWindow(
        False,
        next_open=next_open,
        description=(
            "Próxima ventana: {}".format(next_open.strftime("%d/%m %H:%M"))
            if next_open is not None
            else "Sin próxima ventana disponible"
        ),
    )


def automatic_recreation_decision(
    candidate: AutomaticRecreationCandidate,
    entry: CatalogEntry,
    threshold_days: int,
    today: date,
) -> AutomaticRecreationDecision:
    """Decide whether one configured table must be enqueued.

    Date rules are one-shot for their concrete date. Threshold rules are also
    one-shot while the table remains above the limit, which prevents a stale
    central snapshot from recreating the same table every scheduler tick.
    """

    if candidate.trigger_type == "date":
        try:
            target = date.fromisoformat(candidate.target_date)
        except (TypeError, ValueError):
            return AutomaticRecreationDecision(
                description="La fecha configurada no es válida"
            )
        slot = "date:{}".format(target.isoformat())
        if today < target:
            return AutomaticRecreationDecision(
                slot=slot,
                description="Programada para {}".format(target.strftime("%d/%m/%Y")),
            )
        return AutomaticRecreationDecision(
            due=candidate.last_enqueued_slot not in {slot, "pending:" + slot},
            slot=slot,
            description=(
                "Fecha alcanzada: {}".format(target.strftime("%d/%m/%Y"))
            ),
        )

    threshold = max(1, int(threshold_days))
    if int(entry.age_days) < threshold:
        return AutomaticRecreationDecision(
            rearm=bool(candidate.last_enqueued_slot),
            description="Esperando {} días de edad".format(threshold),
        )
    return AutomaticRecreationDecision(
        due=not bool(candidate.last_enqueued_slot),
        slot="threshold:{}:{}".format(threshold, today.isoformat()),
        description="Umbral alcanzado: {} días".format(threshold),
    )
