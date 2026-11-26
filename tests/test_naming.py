import pytest

from hoist.naming import coerce, to_flagsmith_name, values_match


@pytest.mark.parametrize(
    "src,expected",
    [
        ("ENABLE_NEW_SEARCH", "new_search"),
        ("FEATURE_DARK_MODE", "dark_mode"),
        ("FF_CHECKOUT_V2", "checkout_v2"),
        ("USE_REDIS_CACHE", "redis_cache"),
        ("settings.SHOW_BANNER", "show_banner"),
        ('app.config["FF_DarkMode"]', "dark_mode"),
        ("MAX_UPLOAD_MB", "max_upload_mb"),
        ("BETA_USER_IDS", "beta_user_ids"),
        ("ENABLE_", "enable"),
    ],
)
def test_to_flagsmith_name(src, expected):
    assert to_flagsmith_name(src) == expected


@pytest.mark.parametrize(
    "raw,vt,expected",
    [
        ("true", "bool", True), ("1", "bool", True), ("Yes", "bool", True),
        ("false", "bool", False), ("0", "bool", False), ("", "bool", False),
        (True, "bool", True), ("50", "int", 50), (" 7 ", "int", 7),
        ("2.5", "float", 2.5), (3, "str", "3"), (None, "int", None),
    ],
)
def test_coerce(raw, vt, expected):
    assert coerce(raw, vt) == expected


def test_coerce_rejects_garbage():
    with pytest.raises(ValueError):
        coerce("maybe", "bool")
    with pytest.raises(ValueError):
        coerce(True, "int")


def test_values_match():
    assert values_match("true", True, "bool")
    assert values_match("50", 50, "int")
    assert not values_match("50", 51, "int")
    assert not values_match("maybe", True, "bool")
