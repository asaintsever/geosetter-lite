"""Tests for the C2PA service against pre-generated fixture images.

Fixtures (tests/fixtures/) were generated once with c2pa-python:
- plain.jpg:   JPEG without any C2PA data
- signed.jpg:  JPEG signed with a throwaway test certificate
- tampered.jpg: signed.jpg with modified pixel data (broken signature)
"""
import os
import shutil

from geosetter_lite.services.c2pa_service import C2paService

from conftest import FIXTURES_DIR


def test_plain_image_has_no_credentials():
    service = C2paService()
    report = service.verify(FIXTURES_DIR / "plain.jpg")
    assert report.present is False
    assert report.state is None
    assert report.signature_valid is False
    assert report.signature_invalid is False


def test_signed_image_signature_is_valid():
    service = C2paService()
    report = service.verify(FIXTURES_DIR / "signed.jpg")
    assert report.present is True
    assert report.state == "Valid"
    assert report.signature_valid is True
    assert report.signature_invalid is False
    # Popup fields are populated from the manifest
    assert report.claim_generator
    assert report.issuer
    assert report.issued_on is not None


def test_tampered_image_signature_is_invalid():
    service = C2paService()
    report = service.verify(FIXTURES_DIR / "tampered.jpg")
    assert report.present is True
    assert report.state == "Invalid"
    assert report.signature_invalid is True


def test_peek_returns_none_before_verify():
    service = C2paService()
    assert service.peek(FIXTURES_DIR / "signed.jpg") is None


def test_cache_is_served_and_invalidated_on_modification(tmp_path):
    service = C2paService()
    copy = tmp_path / "signed_copy.jpg"
    shutil.copy2(FIXTURES_DIR / "signed.jpg", copy)

    report = service.verify(copy)
    assert report.present is True
    # Cached report is served without re-reading
    assert service.peek(copy) is report

    # Simulate a file modification (edit) -> cache key changes
    os.utime(copy, (report.issued_on.timestamp() + 100000, report.issued_on.timestamp() + 100000))
    assert service.peek(copy) is None
    fresh = service.verify(copy)
    assert fresh.present is True