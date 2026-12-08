"""Shared HTTP client for the ERCOT Public API: auth, rate limiting, retries.

Authentication (https://developer.ercot.com/applications/pubapi/user-guide/registration-and-authentication/)
needs two things on every request:
  * a subscription key, header "Ocp-Apim-Subscription-Key" (from the API Explorer profile page)
  * an ID token, header "Authorization: Bearer <id_token>", obtained by POSTing the
    API Explorer username and password to ERCOT's Azure B2C login. Tokens last one hour
    and cannot be refreshed, so we fetch a new one shortly before the old one expires.

Credentials come from the environment (never from code or files in the repo):
  ERCOT_API_USERNAME, ERCOT_API_PASSWORD   required (sent to the B2C login to get the token)
  ERCOT_API_SUBSCRIPTION_KEY               optional: if unset, we assume the key header is
                                           added outside this code, e.g. by a Claude Code
                                           cloud "network secret" for api.ercot.com
"""

import os
import time

import requests

API_BASE = "https://api.ercot.com/api/public-reports"
TOKEN_URL = ("https://ercotb2c.b2clogin.com/ercotb2c.onmicrosoft.com/"
             "B2C_1_PUBAPI-ROPC-FLOW/oauth2/v2.0/token")
CLIENT_ID = "fec253ea-0d06-4272-a5e6-b478baeecd70"   # ERCOT's public client id, from the docs
TOKEN_LIFETIME = 55 * 60                             # tokens last 60 min; renew a bit early
RETRY_STATUSES = {429, 500, 502, 503, 504}
# ERCOT's CDN (Imperva) answered a burst of ~1 request/s with HTTP 403 rather than 429.
# We retry 403 a couple of times after a long pause; a genuine permission error still fails.
THROTTLE_403_RETRIES = 2
THROTTLE_403_WAIT = 60


class ErcotAuthError(RuntimeError):
    pass


class ErcotClient:
    def __init__(self, min_interval=2.5, max_retries=5, session=None, env=None):
        env = os.environ if env is None else env
        self.key = env.get("ERCOT_API_SUBSCRIPTION_KEY")
        self.username = env.get("ERCOT_API_USERNAME")
        self.password = env.get("ERCOT_API_PASSWORD")
        missing = [n for n, v in [("ERCOT_API_USERNAME", self.username),
                                  ("ERCOT_API_PASSWORD", self.password)] if not v]
        if missing:
            raise ErcotAuthError(f"missing environment variables: {', '.join(missing)} (see README)")
        self.session = session or requests.Session()
        self.min_interval = min_interval     # seconds between requests (simple rate limit)
        self.max_retries = max_retries
        self._token, self._token_time = None, 0.0
        self._last_request = 0.0
        self.request_count = 0

    # ------------------------------------------------------------------ auth
    def _id_token(self, force=False):
        if not force and self._token and time.time() - self._token_time < TOKEN_LIFETIME:
            return self._token
        r = self.session.post(TOKEN_URL, data={
            "username": self.username,
            "password": self.password,
            "grant_type": "password",
            "scope": f"openid {CLIENT_ID} offline_access",
            "client_id": CLIENT_ID,
            "response_type": "id_token",
        }, timeout=30)
        if r.status_code != 200:
            raise ErcotAuthError(f"token request failed: HTTP {r.status_code} {r.text[:200]}")
        self._token, self._token_time = r.json()["id_token"], time.time()
        return self._token

    # ------------------------------------------------------------------ requests
    def _wait_turn(self):
        gap = time.time() - self._last_request
        if gap < self.min_interval:
            time.sleep(self.min_interval - gap)
        self._last_request = time.time()

    def request(self, url, params=None, json_body=None):
        """GET (or POST, if json_body is given) with auth, rate limiting and retries.
        Returns the requests.Response."""
        if not url.startswith("http"):
            url = API_BASE + url
        refreshed, forbidden = False, 0
        for attempt in range(self.max_retries + 1):
            self._wait_turn()
            headers = {"Authorization": f"Bearer {self._id_token()}"}
            if self.key:   # otherwise a network secret supplies it
                headers["Ocp-Apim-Subscription-Key"] = self.key
            try:
                if json_body is None:
                    r = self.session.get(url, params=params, headers=headers, timeout=120)
                else:
                    r = self.session.post(url, params=params, json=json_body, headers=headers, timeout=300)
            except (requests.ConnectionError, requests.Timeout):
                # A dropped connection or a timeout: wait and try again, like a 5xx.
                if attempt == self.max_retries:
                    raise
                time.sleep(min(5 * 2 ** attempt, 120))
                continue
            self.request_count += 1
            if r.status_code == 200:
                return r
            if r.status_code == 401 and not refreshed:   # token expired early: renew once
                self._id_token(force=True)
                refreshed = True
                continue
            if r.status_code == 403 and forbidden < THROTTLE_403_RETRIES:   # probably CDN throttling
                forbidden += 1
                time.sleep(THROTTLE_403_WAIT * forbidden)
                continue
            if r.status_code in RETRY_STATUSES and attempt < self.max_retries:
                retry_after = r.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.isdigit() else min(5 * 2 ** attempt, 120)
                time.sleep(wait)
                continue
            r.raise_for_status()
        r.raise_for_status()
        return r

    def get_json(self, path, params=None):
        return self.request(path, params).json()

    def download(self, url):
        """Fetch a file (e.g. an archive document) and return its bytes."""
        return self.request(url).content

    def download_bulk(self, emil_id, doc_ids):
        """Download several archive documents in one request (at most the product's
        downloadLimit, usually 1000). Returns the bytes of a zip holding one zip per document."""
        return self.request(f"/archive/{emil_id.lower()}/download", json_body={"docIds": list(doc_ids)}).content
