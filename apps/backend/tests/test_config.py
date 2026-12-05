"""Settings.is_platform_configured: properties must not be called as methods.

Regression: the old code did `getattr(...)()` on the has_*_credentials PROPERTY, which
crashed with TypeError for any platform whose username was unset but credentials were
set (e.g. neetcode with only NEETCODE_REFRESH_TOKEN).
"""

from pydantic import SecretStr

from app.config import Settings


def test_neetcode_configured_by_refresh_token_alone():
    s = Settings(
        github_token=SecretStr("t"), neetcode_refresh_token=SecretStr("rt"), _env_file=None
    )
    assert s.is_platform_configured("neetcode") is True


def test_neetcode_not_configured_when_tokens_missing():
    s = Settings(github_token=SecretStr("t"), _env_file=None)
    assert s.is_platform_configured("neetcode") is False


def test_neetcode_configured_by_id_token_alone():
    s = Settings(github_token=SecretStr("t"), neetcode_id_token=SecretStr("it"), _env_file=None)
    assert s.is_platform_configured("neetcode") is True


def test_credential_only_platforms_do_not_crash():
    # gfg needs username+password together (or a cookie); password alone is False.
    s = Settings(github_token=SecretStr("t"), gfg_username="u", gfg_password=SecretStr("p"), _env_file=None)
    assert s.is_platform_configured("gfg") is True
    s = Settings(github_token=SecretStr("t"), gfg_password=SecretStr("p"), _env_file=None)
    assert s.is_platform_configured("gfg") is False


def test_username_and_blank_values():
    s = Settings(github_token=SecretStr("t"), codeforces_username="cf", _env_file=None)
    assert s.is_platform_configured("codeforces") is True
    s = Settings(github_token=SecretStr("t"), _env_file=None)
    assert s.is_platform_configured("codeforces") is False


def test_code360_configured_by_both_cookies():
    s = Settings(
        github_token=SecretStr("t"),
        code360_studio_rt=SecretStr("rt"),
        code360_ninja_token=SecretStr("ninja"),
        _env_file=None,
    )
    assert s.is_platform_configured("code360") is True


def test_code360_not_configured_when_either_cookie_missing():
    s = Settings(github_token=SecretStr("t"), code360_studio_rt=SecretStr("rt"), _env_file=None)
    assert s.is_platform_configured("code360") is False
    s = Settings(github_token=SecretStr("t"), _env_file=None)
    assert s.is_platform_configured("code360") is False
