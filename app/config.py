"""Settings, read from environment variables.

On Cloud Run these come from the service's variables and Secret Manager.
Locally, put them in a `.env` file (never commit it).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _csv(value: str | None) -> list[str]:
    return [v.strip().lower() for v in (value or "").split(",") if v.strip()]


def _digits(value: str | None) -> str | None:
    if not value:
        return None
    d = "".join(ch for ch in value if ch.isdigit())
    return d or None


@dataclass(frozen=True)
class Settings:
    # Public https URL of this server, e.g. https://zyppia-ads-xxxx.run.app
    public_url: str
    # Google OAuth "Web application" client from the Cloud project
    google_client_id: str
    google_client_secret: str
    # Secret used to seal tokens. Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    token_key: str
    # Who may sign in. Exact emails and/or "@domain.com" entries.
    allowed_emails: list[str] = field(default_factory=list)
    # Zyppia's manager account. Used as login-customer-id for accounts under it.
    mcc_id: str | None = None
    # No longer needed since Sept 2026, still sent if set.
    developer_token: str | None = None
    # Optional allowlist of customer IDs the server may touch. Empty = any
    # account the signed-in user can access.
    allowed_customer_ids: list[str] = field(default_factory=list)

    # Budget or bid increases bigger than this (percent) need an extra, explicit
    # confirmation before they're applied.
    max_increase_pct: float = 50.0
    # Signed-in people who may only read: they can run reports but not change anything.
    read_only_emails: list[str] = field(default_factory=list)
    # Per-account cap on the total daily budget of all enabled campaigns,
    # {customer_id: amount in the account's currency}. Changes that would go over are refused.
    spend_limits: dict[str, float] = field(default_factory=dict)

    # Google Maps Platform API key for the free local rank tracker (Places API (New) only). Optional.
    places_api_key: str | None = None
    # Which connector this server is: "ads" (Zyppia Google Ads), "gmb" (Zyppia GMB: Business Profile + rank
    # tracking) or "seo" (Zyppia SEO: Search Console, GA4 and on-page audits).
    connector: str = "ads"
    # Optional Google API key for PageSpeed Insights (Core Web Vitals). Without one Google's shared quota is used.
    pagespeed_api_key: str | None = None
    # Optional Brave Search API key for Zyppia SEO's link prospecting (free monthly credit).
    brave_api_key: str | None = None
    # Optional keys for Zyppia SEO's AI answer checks (ai_visibility_check). Each one adds that AI engine. The model
    # names can be changed without a code change.
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-flash-latest"
    openai_api_key: str | None = None
    openai_model: str = "gpt-5-mini"
    perplexity_api_key: str | None = None
    perplexity_model: str = "sonar"
    # Zyppia SEO: WordPress sites it may change, {host: (site address, user name, application password)}.
    # From WP_SITES, one site per line: "https://example.com username xxxx xxxx xxxx xxxx xxxx xxxx".
    wp_sites: dict[str, tuple[str, str, str]] = field(default_factory=dict)
    # Secret Manager secret the SEO server reads and adds sites to ("projects/123/secrets/zyppia-wp-sites"), so the
    # one-click WordPress connect works without the shell. Set by scripts/seo.sh.
    wp_secret: str | None = None

    access_token_ttl: int = 3600
    refresh_token_ttl: int = 60 * 60 * 24 * 30

    @property
    def google_redirect_uri(self) -> str:
        return self.public_url.rstrip("/") + "/oauth/google/callback"

    def email_allowed(self, email: str | None) -> bool:
        if not email:
            return False
        email = email.lower()
        for entry in self.allowed_emails:
            if entry.startswith("@") and email.endswith(entry):
                return True
            if entry == email:
                return True
        return False

    def can_edit(self, email: str | None) -> bool:
        return bool(email) and email.lower() not in self.read_only_emails

    def customer_allowed(self, customer_id: str) -> bool:
        return not self.allowed_customer_ids or customer_id in self.allowed_customer_ids


def _limits(value: str | None) -> dict[str, float]:
    """'399-355-6480=100, 1234567890=50' -> {'3993556480': 100.0, '1234567890': 50.0}"""
    out = {}
    for part in (value or "").split(","):
        if "=" not in part:
            continue
        cid, amount = part.split("=", 1)
        cid = _digits(cid)
        if cid:
            out[cid] = float(amount.strip())
    return out


def load_settings() -> Settings:
    missing = [
        k
        for k in ("PUBLIC_URL", "GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET", "TOKEN_KEY", "ALLOWED_EMAILS")
        if not os.environ.get(k)
    ]
    if missing:
        raise RuntimeError(f"Missing required settings: {', '.join(missing)}")
    return Settings(
        public_url=os.environ["PUBLIC_URL"].rstrip("/"),
        google_client_id=os.environ["GOOGLE_OAUTH_CLIENT_ID"],
        google_client_secret=os.environ["GOOGLE_OAUTH_CLIENT_SECRET"],
        token_key=os.environ["TOKEN_KEY"],
        allowed_emails=_csv(os.environ.get("ALLOWED_EMAILS")),
        mcc_id=_digits(os.environ.get("MCC_ID")),
        developer_token=os.environ.get("GOOGLE_ADS_DEVELOPER_TOKEN") or None,
        allowed_customer_ids=[d for d in (_digits(x) for x in _csv(os.environ.get("ALLOWED_CUSTOMER_IDS"))) if d],
        max_increase_pct=float(os.environ.get("MAX_INCREASE_PCT") or 50),
        read_only_emails=_csv(os.environ.get("READ_ONLY_EMAILS")),
        spend_limits=_limits(os.environ.get("SPEND_LIMITS")),
        places_api_key=os.environ.get("PLACES_API_KEY") or None,
        connector=_connector(os.environ.get("CONNECTOR")),
        pagespeed_api_key=os.environ.get("PAGESPEED_API_KEY") or None,
        brave_api_key=os.environ.get("BRAVE_API_KEY") or None,
        gemini_api_key=os.environ.get("GEMINI_API_KEY") or None,
        gemini_model=os.environ.get("GEMINI_MODEL") or "gemini-flash-latest",
        openai_api_key=os.environ.get("OPENAI_API_KEY") or None,
        openai_model=os.environ.get("OPENAI_MODEL") or "gpt-5-mini",
        perplexity_api_key=os.environ.get("PERPLEXITY_API_KEY") or None,
        perplexity_model=os.environ.get("PERPLEXITY_MODEL") or "sonar",
        wp_sites=wp_sites(os.environ.get("WP_SITES")),
        wp_secret=os.environ.get("WP_SECRET") or None,
    )


def wp_sites(value: str | None) -> dict[str, tuple[str, str, str]]:
    """'https://a.com user xxxx xxxx ...' per line -> {'a.com': ('https://a.com', 'user', 'xxxx xxxx ...')}.
    Blank lines and lines starting with # are skipped; a line without a password is an error."""
    out: dict[str, tuple[str, str, str]] = {}
    for n, line in enumerate((value or "").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 3 or not parts[0].startswith("https://"):
            raise RuntimeError(f"WP_SITES line {n} must be 'https://site address  user  application password'.")
        base = parts[0].rstrip("/")
        host = base.split("://", 1)[1].split("/", 1)[0].lower().removeprefix("www.")
        out[host] = (base, parts[1], " ".join(parts[2:]))
    return out


def _connector(value: str | None) -> str:
    v = (value or "ads").strip().lower()
    if v not in ("ads", "gmb", "seo"):
        raise RuntimeError(f"CONNECTOR must be 'ads', 'gmb' or 'seo', not {value!r}")
    return v
