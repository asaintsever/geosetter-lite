"""
C2PA Service - Read and verify C2PA Content Credentials manifests.

Uses the c2pa-python library (Python bindings for c2pa-rs) to detect C2PA
manifest stores embedded in image files and to verify their cryptographic
signature.

Verification is offline-only by design: we report whether the signature is
cryptographically valid ("Valid") or broken ("Invalid"). Trust-list
verification (the "Trusted" state, which requires fetching and checking the
official trust-anchor list) is intentionally out of scope for issue #40.

The library is imported defensively: if the native c2pa library cannot be
loaded on a given platform, the service degrades gracefully (features that
depend on it simply report "no credentials" / an error) instead of crashing
the application.
"""
import json
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Dict, Optional, Tuple

try:
    import c2pa as _c2pa
    _C2PA_IMPORT_ERROR: Optional[str] = None
except Exception as _exc:  # platform-dependent: native library may be missing
    _c2pa = None
    _C2PA_IMPORT_ERROR = str(_exc)
    print(f"Warning: c2pa library unavailable, Content Credentials verification disabled: {_exc}")


@dataclass(frozen=True)
class C2paReport:
    """Result of a C2PA presence check + signature verification."""

    present: bool = False
    state: Optional[str] = None  # "Valid" | "Invalid" | "Trusted" | None
    claim_generator: Optional[str] = None  # "App or device used"
    issuer: Optional[str] = None  # "Issued by"
    issued_on: Optional[datetime] = None
    error: Optional[str] = None

    @property
    def signature_valid(self) -> bool:
        """True when the file has C2PA data and its signature is intact."""
        return self.present and self.state in ("Valid", "Trusted")

    @property
    def signature_invalid(self) -> bool:
        """True when the file has C2PA data but the signature is broken."""
        return self.present and self.state == "Invalid"


class C2paService:
    """Reads and verifies C2PA manifests, caching results per file version.

    Cache entries are keyed by (mtime, size): any metadata write to a file
    automatically invalidates its cached report, which matters because
    editing a signed file breaks its C2PA signature.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cache: Dict[Path, Tuple[Tuple[float, int], C2paReport]] = {}

    @staticmethod
    def is_available() -> bool:
        """True when the c2pa native library could be imported."""
        return _c2pa is not None

    @staticmethod
    def import_error() -> Optional[str]:
        """Reason the c2pa import failed, or None when it succeeded."""
        return _C2PA_IMPORT_ERROR

    @staticmethod
    def _content_key(filepath: Path) -> Tuple[float, int]:
        stat = filepath.stat()
        return (round(stat.st_mtime, 3), stat.st_size)

    def peek(self, filepath: Path) -> Optional[C2paReport]:
        """Return the cached report for filepath, or None if missing/stale.

        Never blocks on I/O other than a stat() call; safe to call from the
        UI thread on every redraw.
        """
        try:
            key = self._content_key(filepath)
        except OSError:
            return None
        with self._lock:
            entry = self._cache.get(filepath)
        if entry is not None and entry[0] == key:
            return entry[1]
        return None

    def verify(self, filepath: Path) -> C2paReport:
        """Read and verify the C2PA manifest store of filepath (cached)."""
        try:
            key = self._content_key(filepath)
        except OSError:
            return C2paReport(error="File not found")

        report = self._verify_uncached(filepath)
        with self._lock:
            self._cache[filepath] = (key, report)
        return report

    def invalidate(self, filepath: Path) -> None:
        """Drop any cached report for filepath."""
        with self._lock:
            self._cache.pop(filepath, None)

    def _verify_uncached(self, filepath: Path) -> C2paReport:
        if _c2pa is None:
            return C2paReport(
                error=_C2PA_IMPORT_ERROR or "c2pa library unavailable"
            )

        try:
            with _c2pa.Reader(str(filepath)) as reader:
                store = json.loads(reader.json() or "{}")
        except Exception as exc:
            # "No JUMBF/C2PA data found" is the common clean case, not an error.
            if type(exc).__name__.endswith("ManifestNotFound"):
                return C2paReport(present=False)
            return C2paReport(error=str(exc))

        manifests = store.get("manifests") or {}
        active = store.get("active_manifest")
        if not active or active not in manifests:
            return C2paReport(present=False)

        manifest = manifests[active]
        signature_info = manifest.get("signature_info") or {}
        generator_info = manifest.get("claim_generator_info") or []
        generator = None
        if (
            isinstance(generator_info, list)
            and generator_info
            and isinstance(generator_info[0], dict)
        ):
            generator = generator_info[0].get("name")

        issued_on = None
        time_str = signature_info.get("time")
        if isinstance(time_str, str):
            try:
                issued_on = datetime.fromisoformat(time_str)
            except ValueError:
                issued_on = None

        return C2paReport(
            present=True,
            state=store.get("validation_state"),
            claim_generator=generator,
            issuer=signature_info.get("issuer") or signature_info.get("common_name"),
            issued_on=issued_on,
        )