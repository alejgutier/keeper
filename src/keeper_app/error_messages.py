from __future__ import annotations

from dataclasses import dataclass
from enum import Enum

from .scheduling import format_bogota_timestamp


class FailureKind(str, Enum):
    LOCKED = "locked"
    CONNECTION = "connection"
    TIMEOUT = "timeout"
    DSN = "dsn"
    AUTHENTICATION = "authentication"
    PERMISSION = "permission"
    SOURCE = "source"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class UserFacingFailure:
    kind: FailureKind
    title: str
    message: str


def classify_impala_failure(raw_error: str) -> FailureKind:
    value = raw_error.casefold()
    if any(
        marker in value
        for marker in (
            "tablelockederror",
            "candado distribuido",
            "candado vencido",
            "ya está bloqueada por",
            "ya esta bloqueada por",
        )
    ):
        return FailureKind.LOCKED
    if any(
        marker in value
        for marker in (
            "im002",
            "data source name not found",
            "dsn está vacío",
            "dsn esta vacio",
            "nombre del dsn",
        )
    ):
        return FailureKind.DSN
    if any(
        marker in value
        for marker in (
            "28000",
            "authentication failed",
            "login failed",
            "kerberos",
            "gssapi",
            "ticket expired",
        )
    ):
        return FailureKind.AUTHENTICATION
    if any(
        marker in value
        for marker in (
            "authorizationexception",
            "permission denied",
            "not authorized",
            "access denied",
            "insufficient privilege",
        )
    ):
        return FailureKind.PERMISSION
    if any(
        marker in value
        for marker in (
            "hyt00",
            "hyt01",
            "timed out",
            "timeout expired",
            "query timeout",
        )
    ):
        return FailureKind.TIMEOUT
    if any(
        marker in value
        for marker in (
            "08s01",
            "08001",
            "08003",
            "08006",
            "communication link failure",
            "connection refused",
            "connection reset",
            "could not refill buffer",
            "could not connect",
            "server is unavailable",
            "unexpected response received from server",
            "network is unreachable",
            "socket error",
        )
    ):
        return FailureKind.CONNECTION
    if any(
        marker in value
        for marker in (
            "table not found",
            "could not resolve table reference",
            "analysisexception",
            "invalid column",
            "unknown column",
            "fecha de medición",
            "fecha de medicion",
            "snapshot no tiene una fecha",
        )
    ):
        return FailureKind.SOURCE
    return FailureKind.UNKNOWN


def technical_summary(raw_error: str) -> str:
    lines = [line.strip() for line in raw_error.splitlines() if line.strip()]
    return lines[-1] if lines else "Error técnico no especificado"


def _remedy(kind: FailureKind) -> str:
    if kind is FailureKind.LOCKED:
        return (
            "Espere al trabajo propietario. Si el candado está vencido, use Recuperar "
            "ahora cuando aparezca en Historial o contacte al administrador de Impala."
        )
    if kind is FailureKind.DSN:
        return "Revise el nombre del DSN y que el driver Cloudera ODBC esté instalado."
    if kind is FailureKind.AUTHENTICATION:
        return "Renueve la sesión corporativa o el ticket Kerberos antes de reintentar."
    if kind is FailureKind.PERMISSION:
        return "La sesión no tiene permisos suficientes; solicite acceso antes de reintentar."
    if kind is FailureKind.TIMEOUT:
        return "Impala excedió el tiempo de espera; revise la VPN o aumente el timeout."
    if kind is FailureKind.SOURCE:
        return "Revise la tabla central configurada y su contrato de columnas."
    if kind is FailureKind.CONNECTION:
        return "Revise la VPN, el DSN y la disponibilidad del coordinador de Impala."
    return "Revise el detalle técnico en la terminal antes de volver a intentarlo."


def catalog_failure_message(
    raw_error: str,
    *,
    local_count: int,
    measured_at: str = "",
) -> UserFacingFailure:
    kind = classify_impala_failure(raw_error)
    titles = {
        FailureKind.LOCKED: "Tabla protegida por una recreación",
        FailureKind.CONNECTION: "Impala no disponible",
        FailureKind.TIMEOUT: "Impala no respondió a tiempo",
        FailureKind.DSN: "Conexión de Impala no configurada",
        FailureKind.AUTHENTICATION: "Sesión de Impala no autenticada",
        FailureKind.PERMISSION: "Acceso a Impala denegado",
        FailureKind.SOURCE: "Catálogo central no válido",
        FailureKind.UNKNOWN: "Catálogo no actualizado",
    }
    if local_count:
        snapshot = (
            format_bogota_timestamp(measured_at, assume_utc_for_naive=True)
            if measured_at
            else "último disponible"
        )
        continuity = (
            "Keeper conservó internamente la copia local de {} tabla(s), correspondiente a {} "
            "(hora de Bogotá), "
            "pero la mantendrá oculta hasta validar el DSN activo. Así no se mostrará información "
            "de otra conexión como si perteneciera al DSN seleccionado. Se reintentará "
            "automáticamente en aproximadamente 10 minutos."
        ).format(local_count, snapshot)
    else:
        continuity = (
            "Keeper todavía no tiene una copia local, por lo que la lista permanecerá vacía. "
            "Se reintentará automáticamente en aproximadamente 10 minutos."
        )
    return UserFacingFailure(
        kind,
        titles[kind],
        "No fue posible actualizar la lista de tablas.\n\n{}\n\n{}\n\n"
        "El detalle técnico quedó en la terminal.".format(continuity, _remedy(kind)),
    )


def operation_failure_message(
    raw_error: str,
    *,
    operation: str,
    table_name: str,
) -> UserFacingFailure:
    kind = classify_impala_failure(raw_error)
    labels = {
        "recreate": "la recreación",
        "purge": "la depuración",
        "stats_full": "el compute stats",
        "stats_incremental": "el compute incremental stats",
        "change_owner": "el cambio de propietario",
    }
    label = labels.get(operation, "la operación")
    if kind in {FailureKind.CONNECTION, FailureKind.TIMEOUT}:
        if operation == "recreate":
            message = (
                "Se perdió la conexión durante {} de {}. Keeper conservó los activos y dejó "
                "el trabajo pausado en su último punto seguro. Pulse Recrear sobre la misma "
                "tabla o Reintentar en Cola: Keeper continuará el mismo trabajo, sin crear "
                "otro código ni duplicar la copia."
            ).format(label, table_name)
        else:
            message = (
                "Se perdió la conexión durante {} de {}. Keeper no puede confirmar desde esta "
                "respuesta si Impala alcanzó a aplicar la instrucción. Actualice el catálogo y "
                "verifique el estado antes de repetirla."
            ).format(label, table_name)
    elif kind is FailureKind.LOCKED:
        message = (
            "Keeper no inició {} de {} porque existe otra recreación activa o "
            "una recuperación pendiente."
        ).format(label, table_name)
    elif kind is FailureKind.PERMISSION:
        message = "Impala rechazó {} de {} por falta de permisos.".format(label, table_name)
    elif kind is FailureKind.AUTHENTICATION:
        message = "La sesión corporativa no pudo autenticarse para ejecutar {} de {}.".format(
            label, table_name
        )
    elif kind is FailureKind.DSN:
        message = "Keeper no pudo abrir el DSN configurado para ejecutar {} de {}.".format(
            label, table_name
        )
    else:
        message = "No fue posible completar {} de {}.".format(label, table_name)
    return UserFacingFailure(
        kind,
        "Operación de Impala incompleta",
        "{} {} El detalle técnico quedó en la terminal.".format(message, _remedy(kind)),
    )
