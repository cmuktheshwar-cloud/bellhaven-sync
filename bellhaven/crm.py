"""Thin client for the Bellhaven CRM sandbox API."""
from __future__ import annotations

import requests

from . import config


class CRMError(RuntimeError):
    pass


class CRMClient:
    def __init__(self, token: str = config.TOKEN, api_url: str = config.API_URL,
                 session: requests.Session | None = None):
        if not token:
            raise CRMError("BH_TOKEN is not set. Put it in .env (see .env.example).")
        self.api_url = api_url
        self.s = session or requests.Session()
        self.s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/json"})

    def _req(self, method: str, path: str, **kw) -> dict:
        resp = self.s.request(method, f"{self.api_url}{path}", timeout=30, **kw)
        if resp.status_code >= 400:
            raise CRMError(f"{method} {path} -> {resp.status_code}: {resp.text[:500]}")
        return resp.json()

    def _paged(self, path: str, params: dict | None = None) -> list[dict]:
        params = dict(params or {}, page_size=200)
        out, page = [], 1
        while True:
            body = self._req("GET", path, params={**params, "page": page})
            out.extend(body["data"])
            if len(out) >= body.get("total", 0) or not body["data"]:
                return out
            page += 1

    def list_accounts(self) -> list[dict]:
        return self._paged("/accounts")

    def list_contacts(self) -> list[dict]:
        return self._paged("/contacts")

    def get_account(self, account_id: str) -> dict:
        return self._req("GET", f"/accounts/{account_id}")

    def update_account(self, account_id: str, fields: dict) -> dict:
        return self._req("PATCH", f"/accounts/{account_id}", json=fields)

    def create_account(self, fields: dict) -> dict:
        return self._req("POST", "/accounts", json=fields)
