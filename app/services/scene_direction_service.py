"""Compatibility wrapper for the semantic scene director.

New code should import :mod:`app.services.scene_director_service`. The old name
is kept because saved reports, tests and downstream scripts already refer to it.
"""
from __future__ import annotations

from app.services.scene_director_service import (
    CAMERA_ANGLES,
    LENS_BY_SHOT,
    MAX_SUBJECT_AREA,
    NEGATIVE_SPACE_ZONES,
    PORTRAIT_GUARD_SHOTS,
    SHOT_SUBJECT_BOX,
    SHOT_TYPES,
    SUBJECT_SCALE_TARGET,
    SceneDirectionService,
    ShotSpec,
)

__all__ = [
    "CAMERA_ANGLES",
    "LENS_BY_SHOT",
    "MAX_SUBJECT_AREA",
    "NEGATIVE_SPACE_ZONES",
    "PORTRAIT_GUARD_SHOTS",
    "SHOT_SUBJECT_BOX",
    "SHOT_TYPES",
    "SUBJECT_SCALE_TARGET",
    "SceneDirectionService",
    "ShotSpec",
]
