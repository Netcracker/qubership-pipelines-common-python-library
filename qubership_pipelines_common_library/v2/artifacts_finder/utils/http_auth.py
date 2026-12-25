import requests
from requests.auth import AuthBase, HTTPBasicAuth


class BearerAuth(AuthBase):
    """Sends a token as a `Bearer` authorization header."""

    def __init__(self, token: str):
        self.token = token

    def __call__(self, request: requests.PreparedRequest) -> requests.PreparedRequest:
        request.headers["Authorization"] = f"Bearer {self.token}"
        return request


def registry_auth(username: str = None, password: str = None, token: str = None) -> AuthBase | None:
    """Return basic auth for a password, bearer auth for a token, or None; a password and a token together are refused.

    The result is meant for `Session.auth`: an auth set there is not replaced by credentials from `.netrc`.
    """
    if password and token:
        raise ValueError("Pass either 'password' or 'token', not both")
    if password:
        return HTTPBasicAuth(username, password)
    if token:
        return BearerAuth(token)
    return None
