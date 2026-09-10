from __future__ import annotations

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSplashScreen

from .build_info import APP_VERSION, PRODUCTION_DATE_DISPLAY


def _font(size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    font = QFont("Segoe UI")
    font.setPixelSize(size)
    font.setWeight(weight)
    return font


def render_keeper_icon(size: int = 512) -> QImage:
    """Render the K/ mark without depending on an external raster asset."""
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    inset = size * 0.035
    frame = QRectF(inset, inset, size - inset * 2, size - inset * 2)
    background = QLinearGradient(frame.topLeft(), frame.bottomRight())
    background.setColorAt(0.0, QColor("#0D2031"))
    background.setColorAt(0.62, QColor("#07121F"))
    background.setColorAt(1.0, QColor("#050B13"))
    painter.setBrush(background)
    painter.setPen(QPen(QColor("#24445A"), max(1.0, size * 0.008)))
    painter.drawRoundedRect(frame, size * 0.19, size * 0.19)

    accent = QLinearGradient(0, 0, size, size)
    accent.setColorAt(0.0, QColor("#62D6FF"))
    accent.setColorAt(1.0, QColor("#1688D4"))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(accent)
    painter.drawRoundedRect(
        QRectF(size * 0.13, size * 0.10, size * 0.29, size * 0.025),
        size * 0.012,
        size * 0.012,
    )

    mark_font = _font(int(size * 0.34), QFont.Weight.Black)
    mark_font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, -size * 0.014)
    painter.setFont(mark_font)
    painter.setPen(QColor("#F4FAFF"))
    painter.drawText(
        QRectF(size * 0.08, size * 0.18, size * 0.84, size * 0.68),
        Qt.AlignmentFlag.AlignCenter,
        "K/",
    )
    painter.end()
    return image


def render_keeper_splash(
    width: int = 760,
    height: int = 440,
    *,
    version: str = APP_VERSION,
    production_date: str = PRODUCTION_DATE_DISPLAY,
) -> QImage:
    """Render the branded splash shown while Keeper starts."""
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

    icon = render_keeper_icon(256)
    painter.drawImage(QRectF(56, 70, 112, 112), icon)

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
    splash.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    return splash
