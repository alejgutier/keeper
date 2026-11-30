from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QIcon,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import QSplashScreen

from .build_info import APP_VERSION, PRODUCTION_DATE_DISPLAY


_RESOURCE_DIR = Path(__file__).resolve().with_name("resources")


def _font(size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


def render_keeper_brand(size: int) -> QImage:
    """Render the brand mark used inside Keeper."""

    renderer = QSvgRenderer(str(_RESOURCE_DIR / "keeper-brand.svg"))
    if not renderer.isValid():
        raise RuntimeError("No se pudo cargar el logotipo de Keeper (keeper-brand.svg).")
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    renderer.render(painter)
    painter.end()
    return image


def create_keeper_app_icon() -> QIcon:
    """Load the same multi-size ICO embedded in the Windows executable."""

    return QIcon(str(_RESOURCE_DIR / "keeper.ico"))


def render_keeper_splash(
    width: int = 760,
    height: int = 440,
    *,
    version: str = APP_VERSION,
    production_date: str = PRODUCTION_DATE_DISPLAY,
) -> QImage:
    """Render the branded splash shown while Keeper starts."""
    icon = render_keeper_brand(112)
    image = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    shell = QRectF(4, 4, width - 8, height - 8)
    background = QLinearGradient(0, 0, width, height)
    background.setColorAt(0.0, QColor("#0D2131"))
    background.setColorAt(0.48, QColor("#081522"))
    background.setColorAt(1.0, QColor("#050B12"))
    painter.setBrush(background)
    painter.setPen(QPen(QColor("#25445A"), 1.4))
    painter.drawRoundedRect(shell, 30, 30)

    painter.setPen(QPen(QColor(77, 180, 230, 30), 1))
    for offset in range(-height, width, 44):
        painter.drawLine(offset, height, offset + height, 0)

    glow = QLinearGradient(width * 0.56, 0, width, height)
    glow.setColorAt(0.0, QColor(30, 141, 195, 0))
    glow.setColorAt(1.0, QColor(30, 141, 195, 42))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(glow)
    painter.drawRoundedRect(QRectF(width * 0.52, 5, width * 0.47, height - 10), 28, 28)

    painter.drawImage(56, 70, icon)

    title_font = _font(56, QFont.Weight.Black)
    title_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 2.5)
    painter.setFont(title_font)
    painter.setPen(QColor("#F3F8FC"))
    painter.drawText(QRectF(197, 64, 505, 78), Qt.AlignmentFlag.AlignVCenter, "KEEPER")

    painter.setFont(_font(14, QFont.Weight.DemiBold))
    painter.setPen(QColor("#63D5FF"))
    painter.drawText(
        QRectF(201, 139, 480, 28),
        Qt.AlignmentFlag.AlignVCenter,
        "GOBIERNO DE TABLAS IMPALA",
    )

    painter.setFont(_font(23, QFont.Weight.DemiBold))
    painter.setPen(QColor("#DCE8EF"))
    painter.drawText(
        QRectF(58, 252, width - 116, 34),
        Qt.AlignmentFlag.AlignVCenter,
        "Preparando el centro de control",
    )

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#183145"))
    painter.drawRoundedRect(QRectF(58, 350, width - 116, 5), 2.5, 2.5)
    loading = QLinearGradient(58, 0, width - 58, 0)
    loading.setColorAt(0.0, QColor("#20A5E8"))
    loading.setColorAt(1.0, QColor("#68D9FF"))
    painter.setBrush(loading)
    painter.drawRoundedRect(QRectF(58, 350, (width - 116) * 0.72, 5), 2.5, 2.5)

    painter.setFont(_font(12, QFont.Weight.DemiBold))
    painter.setPen(QColor("#567487"))
    painter.drawText(
        QRectF(58, 376, width - 116, 24),
        Qt.AlignmentFlag.AlignVCenter,
        "KEEPER CORE {}  ·  PRODUCCIÓN {}".format(version, production_date),
    )
    painter.end()
    return image


def create_splash() -> QSplashScreen:
    splash = QSplashScreen(QPixmap.fromImage(render_keeper_splash()))
    splash.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
    # MainWindow is created while the splash is visible. Keeping the splash on
    # top prevents Windows from placing the newly constructed maximized window
    # over it before the hand-off performed by QSplashScreen.finish().
    splash.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    return splash
