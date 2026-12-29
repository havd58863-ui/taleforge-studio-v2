from scripts.verify_upload import directory_count_matches


def test_source_and_test_directories_allow_additive_growth():
    assert directory_count_matches("app", 103, 95)
    assert directory_count_matches("scripts", 44, 36)
    assert directory_count_matches("tests", 35, 27)


def test_growth_tolerant_directories_still_enforce_minimum_inventory():
    assert not directory_count_matches("tests", 26, 27)


def test_fixed_asset_inventory_still_rejects_unexpected_growth():
    assert not directory_count_matches("assets", 21, 20)
