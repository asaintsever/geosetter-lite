"""Smoke tests for the CR badge widget and the Content Credentials popup."""
import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QLabel

from geosetter_lite.services.c2pa_service import C2paReport
from geosetter_lite.ui.content_credentials import (
    C2paBadgeWidget,
    ContentCredentialsPopup,
    build_c2pa_badge_pixmap,
)


@pytest.fixture(scope="session")
def qapp():
    # Dialogs require a full QApplication, not just QGuiApplication
    app = QApplication.instance() or QApplication([])
    yield app


def test_badge_pixmap_renders_at_device_resolution(qapp):
    pm = build_c2pa_badge_pixmap(20, 2.0)
    assert pm.width() == 40
    assert pm.height() == 40
    assert pm.devicePixelRatio() == 2.0


def test_badge_black_disc_and_white_glyph(qapp):
    pm = build_c2pa_badge_pixmap(20, 1.0)
    img = pm.toImage()
    w_, h_ = img.width(), img.height()
    # top-center: inside the circular disc, above the glyph inset -> black
    top = img.pixelColor(w_ // 2, int(h_ * 0.06))
    assert top.alpha() > 200 and top.lightness() < 60, "black disc missing"
    # corners of the bounding box are outside the inscribed circle
    corner = img.pixelColor(0, 0)
    assert corner.alpha() < 50, "badge should be circular"
    blacks = whites = 0
    for x in range(0, img.width(), 2):
        for y in range(0, img.height(), 2):
            c = img.pixelColor(x, y)
            if c.alpha() > 200 and c.lightness() < 60:
                blacks += 1
            elif c.alpha() > 200 and c.lightness() > 200:
                whites += 1
    assert blacks > 0, "black disc missing"
    assert whites > 0, "white glyph missing"


def test_badge_widget_click_emits_signal(qapp):
    widget = C2paBadgeWidget()
    clicked = []
    widget.clicked.connect(lambda: clicked.append(True))
    event = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        QPointF(5, 5),
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.mousePressEvent(event)
    assert clicked == [True]


def test_popup_valid_shows_status(qapp):
    report = C2paReport(present=True, state="Valid", claim_generator="Acme Cam", issuer="Acme Inc.")
    popup = ContentCredentialsPopup(report)
    texts = " ".join(label.text() for label in popup.findChildren(QLabel))
    assert "Content Credentials" in texts
    assert "available for this media" in texts
    assert "Acme Cam" in texts
    assert "Acme Inc." in texts


def test_popup_invalid_reports_invalid_signature(qapp):
    report = C2paReport(present=True, state="Invalid")
    popup = ContentCredentialsPopup(report)
    texts = " ".join(label.text() for label in popup.findChildren(QLabel))
    assert "invalid" in texts.lower()