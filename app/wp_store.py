"""Where Zyppia SEO keeps its WordPress logins: one Secret Manager secret (zyppia-wp-sites by default).

The text is the same as WP_SITES: one line per site, "https://site login application-password". The server reads
the latest version (so a site connected on one instance shows up on the others) and adds a new version when a site
is connected with the one-click flow. It signs in as Cloud Run's own service account via the metadata server, so
no key is stored anywhere.
"""

from __future__ import annotations

import base64
import time
from typing import Any, Callable

import httpx

METADATA_TOKEN = "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
API = "https://secretmanager.googleapis.com/v1"


class StoreError(Exception):
    pass


class SecretStore:
    def __init__(self, secret: str, http: Callable[..., Any] | None = None):
        # secret: "projects/<number or id>/secrets/<name>"
        self.secret = secret.strip().rstrip("/")
        self.http = http or httpx.request
        self._token: tuple[str, float] | None = None

    def _auth(self) -> dict[str, str]:
        if not self._token or self._token[1] < time.time() + 60:
            try:
                r = self.http("GET", METADATA_TOKEN, headers={"Metadata-Flavor": "Google"}, timeout=10)
                r.raise_for_status()
                data = r.json()
            except Exception as e:  # noqa: BLE001 - any failure means the same thing to the person
                raise StoreError(f"Couldn't get the server's Google sign-in ({type(e).__name__}).") from None
            self._token = (data["access_token"], time.time() + int(data.get("expires_in", 300)))
        return {"Authorization": f"Bearer {self._token[0]}"}

    def load(self) -> str:
        r = self.http("GET", f"{API}/{self.secret}/versions/latest:access", headers=self._auth(), timeout=20)
        if r.status_code == 404:
            return ""
        if r.status_code >= 400:
            raise StoreError(self._explain(r, "read"))
        return base64.b64decode(r.json()["payload"]["data"]).decode()

    def save(self, text: str) -> None:
        body = {"payload": {"data": base64.b64encode(text.encode()).decode()}}
        r = self.http("POST", f"{API}/{self.secret}:addVersion", headers=self._auth(), json=body, timeout=20)
        if r.status_code >= 400:
            raise StoreError(self._explain(r, "save to"))

    def _explain(self, r: Any, verb: str) -> str:
        name = self.secret.rsplit("/", 1)[-1]
        if r.status_code == 403:
            return (f"The server isn't allowed to {verb} the {name} secret. Run 'bash seo.sh' once in Cloud Shell "
                    "(it gives the permission).")
        return f"Couldn't {verb} the {name} secret (error {r.status_code})."
