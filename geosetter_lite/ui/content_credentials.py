"""
Content Credentials (C2PA) UI helpers.

- `C2paBadgeWidget`: the small "CR" badge overlaid on the image viewer for
  media carrying Content Credentials - the official "cr" glyph in white on a
  black circle, like what social networks display. It is a
  native widget rendered at device resolution, so it stays sharp on HiDPI
  displays; clicking it emits `clicked`.
- `ContentCredentialsPopup`: the frameless card shown when the badge is
  clicked. It reports the C2PA status (app/device used, issuer, issue date)
  and flags invalid signatures.
"""
import re
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QByteArray, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..services.c2pa_service import C2paReport

# Badge geometry in CSS pixels (the widget renders at device resolution).
BADGE_MARGIN_CSS = 8
BADGE_SIZE_CSS = 20

# Official Content Credentials icon (black glyph on transparent background),
# bundled with the app. Source:
# https://c2pa.org/introducing-official-content-credentials-icon/
# (via Wikimedia Commons File:Content_Credentials_icon.svg, public domain;
# the icon itself is trademarked - it is used here only to indicate that the
# media carries Content Credentials, its intended purpose).
_ICON_SVG = (
    Path(__file__).resolve().parents[1]
    / "resources"
    / "content_credentials_icon.svg"
)

try:
    from PySide6.QtSvg import QSvgRenderer
except Exception:  # pragma: no cover - QtSvg ships with the PySide6 wheel
    QSvgRenderer = None

LEARN_MORE_URL = "https://contentcredentials.org/"

_filled_icon_cache: Optional[QByteArray] = None


def _filled_icon_svg() -> Optional[QByteArray]:
    """Derive the filled variant of the official icon artwork.

    The official SVG path holds several subpaths and uses the even-odd fill
    rule, which renders it as an outline (arc band + letters). Dropping the
    first (arc band) subpath makes even-odd render the bubble silhouette
    filled with the "cr" letters knocked out - the filled style platforms
    display on dark badges. Returns None on any parsing problem (the caller
    then falls back to a drawn chip).
    """
    global _filled_icon_cache
    if _filled_icon_cache is not None:
        return _filled_icon_cache
    try:
        text = _ICON_SVG.read_text()
        match = re.search(r'd="([^"]+)"', text)
        if match is None:
            return None
        d = match.group(1)
        movetos = [i for i, ch in enumerate(d) if ch == "M"]
        if len(movetos) < 2:
            return None
        filled_d = d[movetos[1]:]
        _filled_icon_cache = QByteArray(
            (text[: match.start(1)] + filled_d + text[match.end(1):]).encode("utf-8")
        )
        return _filled_icon_cache
    except Exception:
        return None


def build_c2pa_badge_pixmap(css_size: float = BADGE_SIZE_CSS, dpr: float = 1.0) -> QPixmap:
    """Render the badge at *dpr* resolution: white rounded square + official
    black "cr" glyph (drawn fallback if SVG rendering is unavailable)."""
    dpr = max(float(dpr), 1.0)
    device_size = max(int(round(css_size * dpr)), 1)

    pm = QPixmap(device_size, device_size)
    pm.setDevicePixelRatio(dpr)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)

    # NOTE: with a devicePixelRatio set on the pixmap, QPainter works in
    # logical (CSS) units - the backend scales to device pixels, which keeps
    # the vector glyph sharp. Geometry below is therefore in css_size units.

    # Black circular disc (dark variant, like the social-network overlays)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, 255))
    painter.drawEllipse(QRectF(0, 0, css_size, css_size))

    # Official glyph rendered white, centered on the disc
    inset = css_size * 0.12
    glyph_rect = QRectF(inset, inset, css_size - 2 * inset, css_size - 2 * inset)
    rendered = False
    svg_bytes = _filled_icon_svg() if QSvgRenderer is not None else None
    if svg_bytes is not None:
        renderer = QSvgRenderer(svg_bytes)
        if renderer.isValid():
            # Render the glyph at device resolution, then recolor it white
            # (SourceIn keeps the alpha channel and replaces the color).
            glyph = QPixmap(device_size, device_size)
            glyph.fill(Qt.GlobalColor.transparent)
            gp = QPainter(glyph)
            renderer.render(gp, QRectF(0, 0, device_size, device_size))
            gp.end()
            gp = QPainter(glyph)
            gp.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
            gp.fillRect(glyph.rect(), QColor(255, 255, 255, 255))
            gp.end()
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawPixmap(glyph_rect, glyph, QRectF(0, 0, device_size, device_size))
            rendered = True
    if not rendered:
        font = QFont()
        font.setBold(True)
        font.setPixelSize(int(css_size * 0.45))
        painter.setFont(font)
        painter.setPen(QColor(255, 255, 255, 255))
        painter.drawText(glyph_rect, Qt.AlignmentFlag.AlignCenter, "cr")
    painter.end()

    return pm


class C2paBadgeWidget(QLabel):
    """Small CR badge overlaid on the image viewer; clicking emits `clicked`."""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setFixedSize(int(BADGE_SIZE_CSS), int(BADGE_SIZE_CSS))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("Content Credentials")
        self._refresh_pixmap()

    def _refresh_pixmap(self) -> None:
        self.setPixmap(build_c2pa_badge_pixmap(BADGE_SIZE_CSS, self.devicePixelRatioF()))

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


def _section_icon(kind: str, size: int = 16, color: QColor = QColor(90, 90, 90)) -> QPixmap:
    """Draw a small line icon (laptop or shield) for the popup sections."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pm)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    pen = QPen(color)
    pen.setWidthF(1.4)
    painter.setPen(pen)
    painter.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "laptop":
        painter.drawRoundedRect(QRect(3, 4, size - 6, size - 9), 1.5, 1.5)
        painter.drawLine(QPoint(1, size - 3), QPoint(size - 1, size - 3))
    else:  # shield
        path = QPainterPath()
        path.moveTo(size / 2, 1.5)
        path.lineTo(size - 2.5, 4)
        path.lineTo(size - 2.5, size / 2)
        path.quadTo(QPoint(size - 2.5, size - 4), QPoint(size / 2, size - 1.5))
        path.quadTo(QPoint(2.5, size - 4), QPoint(2.5, size / 2))
        path.lineTo(2.5, 4)
        path.closeSubpath()
        painter.drawPath(path)
    painter.end()
    return pm


class ContentCredentialsPopup(QDialog):
    """Frameless "Content Credentials" card opened by clicking the CR badge."""

    def __init__(self, report: C2paReport, parent: Optional[QWidget] = None):
        super().__init__(
            parent,
            Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog,
        )
        self.report = report
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        card = QWidget()
        card.setObjectName("ccCard")
        card.setStyleSheet(
            "#ccCard {"
            " background-color: #ffffff;"
            " border: 1px solid #d0d0d0;"
            " border-radius: 10px;"
            " }"
            " QLabel { color: #1a1a1a; background: transparent; }"
        )
        layout.addWidget(card)

        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(16, 14, 16, 14)
        card_layout.setSpacing(8)

        # Header: title + close button
        header = QHBoxLayout()
        title = QLabel("Content Credentials")
        title_font = QFont()
        title_font.setBold(True)
        title_font.setPixelSize(14)
        title.setFont(title_font)
        header.addWidget(title)
        header.addStretch()

        close_button = QPushButton("✕")
        close_button.setFlat(True)
        close_button.setFixedSize(24, 24)
        close_button.setCursor(Qt.CursorShape.PointingHandCursor)
        close_button.setStyleSheet(
            "QPushButton { border: none; color: #555; font-size: 13px; }"
            " QPushButton:hover { color: #000; }"
        )
        close_button.clicked.connect(self.close)
        header.addWidget(close_button)
        card_layout.addLayout(header)

        # Invalid-signature warning banner
        if self.report.signature_invalid:
            banner = QLabel(
                "⚠ The signature of this media is invalid: the content may have "
                "been altered since it was signed, or the signing certificate "
                "is not trusted."
            )
            banner.setWordWrap(True)
            banner.setStyleSheet(
                "background-color: #fdecea; color: #b3261e; border-radius: 6px; "
                "padding: 8px; font-size: 12px;"
            )
            card_layout.addWidget(banner)

        # Status line
        if self.report.signature_valid:
            status_text = "Source or history information is available for this media."
        elif self.report.signature_invalid:
            status_text = "Content Credentials are present but could not be verified."
        elif self.report.error:
            status_text = "Content Credentials could not be verified."
        else:
            status_text = "Verifying Content Credentials…"
        status = QLabel(status_text)
        status.setWordWrap(True)
        status.setStyleSheet("font-size: 12px;")
        card_layout.addWidget(status)

        learn_more = QLabel(f'<a href="{LEARN_MORE_URL}">Learn more</a>')
        learn_more.setOpenExternalLinks(True)
        learn_more.setStyleSheet("font-size: 12px; color: #1a6fd4;")
        card_layout.addWidget(learn_more)

        # App or device used
        card_layout.addWidget(self._field_label("App or device used"))
        card_layout.addLayout(
            self._field_row("laptop", self.report.claim_generator or "Unknown")
        )

        # Issued by
        card_layout.addWidget(self._field_label("Issued by"))
        issued_value = self.report.issuer or "Unknown"
        card_layout.addLayout(self._field_row("shield", issued_value))
        if self.report.issued_on is not None:
            date_label = QLabel(
                "Issued on " + self.report.issued_on.strftime("%B %d, %Y")
            )
            date_label.setStyleSheet("font-size: 11px; color: #777; margin-left: 22px;")
            card_layout.addWidget(date_label)

        self.setFixedWidth(320)
        self.adjustSize()

    def _field_label(self, text: str) -> QLabel:
        label = QLabel(text)
        font = QFont()
        font.setBold(True)
        font.setPixelSize(12)
        label.setFont(font)
        label.setStyleSheet("font-size: 12px; color: #333;")
        return label

    def _field_row(self, icon_kind: str, value: str) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        icon_label = QLabel()
        icon_label.setPixmap(_section_icon(icon_kind))
        icon_label.setFixedSize(18, 18)
        row.addWidget(icon_label)

        value_label = QLabel(value)
        value_label.setWordWrap(True)
        value_label.setStyleSheet("font-size: 12px;")
        row.addWidget(value_label, 1)
        return row

    def show_at(self, anchor: QPoint) -> None:
        """Show the card with its top-left corner near *anchor* (global coords),
        clamped to the available screen area."""
        self.adjustSize()
        screen = self.screen() or self.window().screen() if self.window() else None
        geo = screen.availableGeometry() if screen else None
        x = anchor.x()
        y = anchor.y()
        if geo is not None:
            x = min(max(x, geo.left() + 4), geo.right() - self.width() - 4)
            y = min(max(y, geo.top() + 4), geo.bottom() - self.height() - 4)
        self.move(QPoint(x, y))
        self.show()
        self.raise_()
        self.activateWindow()