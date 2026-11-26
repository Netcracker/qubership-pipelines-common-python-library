import logging
import os
import tempfile

from pathlib import Path

import httpx

from qubership_pipelines_common_library.v2.appregdef_client.model.errors import DownloadAttempt

_HTTP_ERRORS = (httpx.HTTPError, httpx.InvalidURL)

logger = logging.getLogger(__name__)


async def fetch_bytes(client: httpx.AsyncClient, url: str, attempts: list[DownloadAttempt], auth: httpx.BasicAuth | None) -> bytes | None:
    """Fetch a response body, recording a failed attempt and returning None."""
    try:
        response = await client.get(url, auth=auth)
    except _HTTP_ERRORS as error:
        logger.debug("Request failed for '%s': %s", url, error)
        attempts.append(DownloadAttempt(url, error=str(error)))
        return None
    if response.status_code == 200:
        return response.content
    logger.debug("HTTP %s for '%s'", response.status_code, url)
    attempts.append(DownloadAttempt(url, response.status_code))
    return None


def write_artifact_bytes(target_path: Path, data: bytes) -> Path:
    """Write bytes atomically to the target file and return its path."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(prefix=f".{target_path.name}.", suffix=".tmp", dir=target_path.parent)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
        os.replace(temp_name, target_path)
    finally:
        if os.path.exists(temp_name):
            os.remove(temp_name)
    return target_path
