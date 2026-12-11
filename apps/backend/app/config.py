"""Application settings, loaded from the monorepo-root .env."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

# apps/backend/app/config.py -> repository root
REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
ENV_FILE = REPOSITORY_ROOT / ".env"  # absolute: independent of the working directory


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        env_ignore_empty=True,  # "LEETCODE_SESSION=" means "not configured"
        extra="ignore",  # .env also holds settings for other providers
    )

    # Option 1: LEETCODE_USERNAME (handle or email) + LEETCODE_PASSWORD.
    # Option 2: LEETCODE_SESSION + LEETCODE_CSRF_TOKEN cookies.
    # When both are set, password login wins; LEETCODE_USERNAME alone scrapes public data.
    leetcode_username: str | None = None
    leetcode_password: SecretStr | None = None
    leetcode_session: SecretStr | None = None
    leetcode_csrf_token: SecretStr | None = None
    leetcode_client_id: str = "ygJF62H9xIg1dFw8d4xbshx5Ehn7M8sCnA69Y8IR"
    leetcode_client_secret: SecretStr = SecretStr(
        "pbkdf2_sha256$260000$Lr0ac7biEMTuY3U0E2tbij$"
        "uMOVgNwbRO0wW++bubifGi7+gelfkT4eMyeyzDeIZfQ="
    )
    leetcode_concurrency: int = 4  # max in-flight page requests during a full build/rebuild
    cses_username: str | None = None
    cses_password: SecretStr | None = None
    codeforces_username: str | None = None
    github_token: SecretStr | None = None
    github_username: str | None = None
    github_gist_id: str | None = None
    github_gist_name: str = "developer-profile-aggregator:snapshots"
    codechef_username: str | None = None
    hackerrank_username: str | None = None
    # GeeksforGeeks: either a raw browser cookie string (gfg_cookie), or
    # gfg_username + gfg_password. The cookie wins when both are set.
    # NeetCode: a Firebase refresh token (long-lived) or ID token (~1 h). The web app
    # keeps them in IndexedDB (firebaseLocalStorageDb -> stsTokenManager).
    neetcode_username: str | None = None  # informational; the handle comes from getUserInfo
    neetcode_refresh_token: SecretStr | None = None
    neetcode_id_token: SecretStr | None = None
    neetcode_concurrency: int = 8  # max in-flight daily-activity requests
    gfg_cookie: SecretStr | None = None
    gfg_username: str | None = None
    gfg_password: SecretStr | None = None
    gfg_concurrency: int = 32  # max in-flight requests to GFG
    gfg_utc_offset_minutes: int = 330  # GFG's "subtime" strings are IST (UTC+5:30)
    # Naukri Code360: the two cookies that are enough to scrape, copied from a
    # logged-in browser. studio_rt (httpOnly refresh token) mints the 1-hour
    # studio_at; ninja_auth_token is the 30-day API token.
    code360_studio_rt: SecretStr | None = None
    code360_ninja_token: SecretStr | None = None
    code360_concurrency: int = 8  # max in-flight requests to Code360
    request_timeout: float = 15.0
    data_refresh_interval_hours: float = Field(default=24.0, gt=0)
    # False (default): only COMPLETE scrapes are stored in the Gist; partial scrapes are
    # rejected and never create or replace a snapshot. True: partial scrapes may also be
    # stored (a complete snapshot is never regressed to partial). Useful for platforms
    # whose crawls cannot always finish (CodeChef rate limits mid-history).
    allow_partial_snapshots: bool = False
    # Comma-separated browser origins allowed to call the API. No wildcard.
    cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    @property
    def has_leetcode_credentials(self) -> bool:
        """True when username+password or session+CSRF cookies are present.
        Says nothing about validity until an authenticated request is made."""
        has_login = bool(
            self.leetcode_username
            and self.leetcode_username.strip()
            and self.leetcode_password is not None
            and self.leetcode_password.get_secret_value().strip()
        )
        has_cookies = all(
            secret is not None and secret.get_secret_value().strip()
            for secret in (self.leetcode_session, self.leetcode_csrf_token)
        )
        return has_login or has_cookies

    @property
    def has_cses_credentials(self) -> bool:
        """True when username and password are both present. Says nothing about
        validity: that is only known once a login is attempted."""
        return bool(
            self.cses_username
            and self.cses_username.strip()
            and self.cses_password is not None
            and self.cses_password.get_secret_value().strip()
        )

    @property
    def has_gfg_credentials(self) -> bool:
        """True when a cookie, or both username and password, are present. Says
        nothing about validity: that is only known once a login is attempted."""
        has_cookie = (
            self.gfg_cookie is not None and bool(self.gfg_cookie.get_secret_value().strip())
        )
        has_login = bool(
            self.gfg_username
            and self.gfg_username.strip()
            and self.gfg_password is not None
            and self.gfg_password.get_secret_value().strip()
        )
        return has_cookie or has_login

    @property
    def has_code360_credentials(self) -> bool:
        """True when both Code360 cookies are present. Says nothing about
        validity: that is only known once the refresh exchange is made."""
        return all(
            secret is not None and secret.get_secret_value().strip()
            for secret in (self.code360_studio_rt, self.code360_ninja_token)
        )

    @property
    def has_neetcode_credentials(self) -> bool:
        """True when either Firebase token is present. Says nothing about validity:
        that is only known once the token is exchanged and a call is made."""
        return bool(
            (self.neetcode_refresh_token is not None and self.neetcode_refresh_token.get_secret_value().strip())
            or (self.neetcode_id_token is not None and self.neetcode_id_token.get_secret_value().strip())
        )

    @property
    def has_codeforces_username(self) -> bool:
        """True when CODEFORCES_USERNAME is set. Its API is public; there are no
        credentials to check."""
        return bool(self.codeforces_username and self.codeforces_username.strip())

    @property
    def has_codechef_username(self) -> bool:
        """True when CODECHEF_USERNAME is set. Its API is public; there are no
        credentials to check."""
        return bool(self.codechef_username and self.codechef_username.strip())

    @property
    def has_hackerrank_username(self) -> bool:
        """True when HACKERRANK_USERNAME is set. Its API is public; there are no
        credentials to check."""
        return bool(self.hackerrank_username and self.hackerrank_username.strip())

    def is_platform_configured(self, platform: str) -> bool:
        """True when the platform has a username or credentials set in the environment."""
        username = getattr(self, f"{platform}_username", None)
        if username and username.strip():
            return True
        has_credentials = getattr(self, f"has_{platform}_credentials", None)
        if callable(has_credentials):  # bound method, if any adapter adds one
            return bool(has_credentials())
        return bool(has_credentials)  # property access already returned the value


@lru_cache
def get_settings() -> Settings:
    return Settings()