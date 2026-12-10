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


def test_leetcode_configured_by_credentials_alone():
    # LEETCODE_USERNAME is optional: without it the handle is detected from the
    # session, so cookies alone must mark the platform configured.
    s = Settings(
        github_token=SecretStr("t"),
        leetcode_session=SecretStr("s"),
        leetcode_csrf_token=SecretStr("c"),
        _env_file=None,
    )
    assert s.has_leetcode_credentials is True
    assert s.is_platform_configured("leetcode") is True


def test_leetcode_configured_by_username_and_password():
    s = Settings(
        github_token=SecretStr("t"),
        leetcode_username="u",
        leetcode_password=SecretStr("p"),
        _env_file=None,
    )
    assert s.has_leetcode_credentials is True
    assert s.is_platform_configured("leetcode") is True


def test_leetcode_password_alone_is_not_configured():
    s = Settings(github_token=SecretStr("t"), leetcode_password=SecretStr("p"), _env_file=None)
    assert s.has_leetcode_credentials is False
    assert s.is_platform_configured("leetcode") is False


def test_leetcode_client_defaults_and_overrides():
    default_s = Settings(_env_file=None)
    assert default_s.leetcode_client_id == "ygJF62H9xIg1dFw8d4xbshx5Ehn7M8sCnA69Y8IR"
    assert default_s.leetcode_client_secret.get_secret_value().startswith("pbkdf2_sha256$")

    custom_s = Settings(
        leetcode_client_id="cid",
        leetcode_client_secret=SecretStr("csec"),
        _env_file=None,
    )
    assert custom_s.leetcode_client_id == "cid"
    assert custom_s.leetcode_client_secret.get_secret_value() == "csec"


def test_leetcode_not_configured_without_username_or_credentials():
    s = Settings(github_token=SecretStr("t"), _env_file=None)
    assert s.has_leetcode_credentials is False
    assert s.is_platform_configured("leetcode") is False
