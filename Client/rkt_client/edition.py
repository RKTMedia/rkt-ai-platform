"""Public edition defaults; users configure their own compute endpoints."""
from .personal_defaults import (
    CHANNEL,
    COMPUTES,
    ENROLLMENT,
    PRESETS,
    PRODUCT,
    ROOTS,
    SHORTCUT_PRESETS,
)

CORPORATE = False
DEFAULT = None
MEDIA_PRESET = None


def install_compute_profiles(config):
    profiles = config.setdefault('compute_profiles', {})
    for key, defaults in COMPUTES.items():
        profiles.setdefault(key, dict(defaults))
    return profiles
