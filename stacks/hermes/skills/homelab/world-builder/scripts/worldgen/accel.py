"""Optional speed-ups. The library runs on plain Python; numpy (vectorised
field sampling, mesh simplification) and scikit-image (marching cubes) make
blob shapes finer and faster when the sandbox image ships them.

WORLDGEN_PURE=1 (or accel.FORCE_PURE = True) pretends neither is installed:
the tests use it to keep the fallback path honest.
"""

import os

FORCE_PURE = os.environ.get("WORLDGEN_PURE", "").strip() not in ("", "0", "false", "no")

try:  # pragma: no cover - depends on the image
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None

try:  # pragma: no cover
    from skimage import measure as _measure
except Exception:  # noqa: BLE001 - ImportError, or a broken scipy underneath
    _measure = None


def numpy():
    """The numpy module, or None (not installed / forced pure)."""
    return None if FORCE_PURE else _np


def marching_cubes():
    """skimage.measure.marching_cubes, or None."""
    if FORCE_PURE or _np is None or _measure is None:
        return None
    return _measure.marching_cubes


def mode():
    """'numpy+skimage' | 'numpy' | 'pure' -- printed in write()'s summary."""
    if numpy() is None:
        return "pure"
    return "numpy+skimage" if marching_cubes() else "numpy"
