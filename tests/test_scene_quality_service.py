"""Directed scene repair plans for visual review failures."""

from app.services.scene_quality_service import SceneQualityService


def test_spread_right_page_failure_repairs_the_shared_left_page():
    service = SceneQualityService()
    manifest = {
        "items": [
            {
                "page": 7,
                "filename": "spread_007_008.png",
                "characters": ["Maya", "Noor"],
                "shot_spec": {
                    "shot_type": "wide",
                    "focal_point": "Maya opens the lantern",
                },
            },
            {
                "page": 8,
                "filename": "spread_007_008.png",
                "reuse_page": 7,
                "characters": ["Maya", "Noor"],
            },
        ]
    }
    review = {
        "failures": [
            {
                "page": 8,
                "defects": ["character_count mismatch", "anatomy_ok failed"],
                "observed_shot_type": "wide",
            }
        ]
    }

    plan = service.repair_plan(
        review,
        manifest,
        book={
            "pages": [
                {"page": 7, "scene": "Maya opens the lantern"},
                {"page": 8, "scene": "Noor joins Maya"},
            ]
        },
    )

    assert 7 in plan
    assert 8 not in plan
    assert "exactly 2" in plan[7]["prompt_extra"]
    assert "Maya, Noor" in plan[7]["prompt_extra"]
    assert "Maya opens the lantern" in plan[7]["prompt_extra"]
    assert "Noor joins Maya" in plan[7]["prompt_extra"]
    assert "extra characters" in plan[7]["negative_extra"]


def test_repair_plan_targets_identity_clothing_and_scene_mismatches():
    service = SceneQualityService()
    manifest = {
        "items": [
            {
                "page": 3,
                "characters": ["Maya"],
                "shot_spec": {"shot_type": "medium", "focal_point": "Maya holds a lantern"},
            }
        ]
    }
    review = {
        "failures": [
            {
                "page": 3,
                "defects": [
                    "identity_match failed",
                    "clothing_ok failed",
                    "scene_match failed",
                ],
            }
        ]
    }

    plan = service.repair_plan(review, manifest, book={"title": "Lantern Path"})

    assert "approved reference" in plan[3]["prompt_extra"]
    assert "clothing and props" in plan[3]["prompt_extra"]
    assert "Maya holds a lantern" in plan[3]["prompt_extra"]
    assert "wrong outfit" in plan[3]["negative_extra"]


def test_numeric_candidate_failure_requests_print_quality_recovery():
    service = SceneQualityService()
    plan = service.repair_plan(
        {
            "failures": [
                {
                    "page": 3,
                    "defects": ["no numeric quality-passing image candidate is available"],
                }
            ]
        },
        {"items": [{"page": 3, "characters": ["Maya"], "shot_spec": {"shot_type": "wide"}}]},
    )

    assert plan[3]["seed_offset"] >= 2003
    assert "high-resolution print-ready" in plan[3]["prompt_extra"]
    assert "compression artifacts" in plan[3]["negative_extra"]



def test_repair_plan_targets_snake_case_focal_gutter_and_composition_failures():
    service = SceneQualityService()
    manifest = {
        "items": [
            {
                "page": 4,
                "characters": ["Maya", "Noor"],
                "gutter_side": "left",
                "shot_spec": {
                    "shot_type": "medium",
                    "subject_scale_target": 0.36,
                    "focal_point": "Maya opens the lantern",
                    "composition": "foreground bridge, midground characters, distant forest",
                },
            }
        ]
    }
    review = {
        "failures": [
            {
                "page": 4,
                "observed_shot_type": "medium",
                "defects": [
                    "subject too dominant: subject_area_ratio 0.74",
                    "required visual check focal_point_present failed",
                    "required visual check environment_visible failed",
                    "required visual check gutter_clear failed",
                    "required visual check composition_ok failed",
                ],
            }
        ]
    }

    plan = service.repair_plan(review, manifest)

    assert plan[4]["shot_type"] == "medium_full"
    assert "Maya opens the lantern" in plan[4]["prompt_extra"]
    assert "foreground bridge" in plan[4]["prompt_extra"]
    assert "full environment visible" in plan[4]["prompt_extra"]
    assert "binding edge" in plan[4]["prompt_extra"]
    assert "portrait" in plan[4]["negative_extra"]
    assert "binding gutter" in plan[4]["negative_extra"]


def test_repair_plan_does_not_retry_when_expected_character_metadata_is_missing():
    service = SceneQualityService()
    plan = service.repair_plan(
        {
            "failures": [
                {
                    "page": 2,
                    "defects": ["expected character list missing from scene manifest"],
                }
            ]
        },
        {"items": [{"page": 2, "shot_spec": {"shot_type": "wide"}}]},
    )

    assert plan == {}
