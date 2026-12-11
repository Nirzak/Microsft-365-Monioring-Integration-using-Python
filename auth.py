import os
import threading
import msal
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

_lock = threading.Lock()
_msal_app: msal.ConfidentialClientApplication | None = None
_http_session: requests.Session | None = None

GRAPH_SCOPE = ["https://graph.microsoft.com/.default"]


def _get_msal_app() -> msal.ConfidentialClientApplication:
    global _msal_app
    if _msal_app is None:
        tenant_id = os.environ["AZURE_TENANT_ID"]
        client_id = os.environ["AZURE_CLIENT_ID"]
        client_secret = os.environ["AZURE_CLIENT_SECRET"]
        authority = f"https://login.microsoftonline.com/{tenant_id}"
        _msal_app = msal.ConfidentialClientApplication(
            client_id,
            authority=authority,
            client_credential=client_secret,
        )
    return _msal_app


def get_access_token() -> str:
    """Acquire an access token for Microsoft Graph using cached MSAL client."""
    with _lock:
        app = _get_msal_app()
        result = app.acquire_token_silent(GRAPH_SCOPE, account=None)
        if not result:
            result = app.acquire_token_for_client(scopes=GRAPH_SCOPE)

    if "access_token" not in result:
        raise RuntimeError(
            f"MSAL token error: {result.get('error_description') or result.get('error') or 'unknown error'}"
        )

    return result["access_token"]


def get_http_session() -> requests.Session:
    """Return a shared requests.Session configured with Graph API retry logic."""
    global _http_session
    with _lock:
        if _http_session is None:
            session = requests.Session()
            retry = Retry(
                total=3,
                backoff_factor=1,
                status_forcelist=[429, 500, 502, 503, 504],
                allowed_methods=["GET", "PUT"],
                respect_retry_after_header=True,
            )
            adapter = HTTPAdapter(max_retries=retry)
            session.mount("https://", adapter)
            _http_session = session
        return _http_session
