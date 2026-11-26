import re

from xml.etree import ElementTree

from qubership_pipelines_common_library.v2.appregdef_client.model.download import MavenArtifactRequest

METADATA_FILENAME = "maven-metadata.xml"
ARTIFACT_EXTENSION = "json"
TIMESTAMPED_VERSION_PATTERN = re.compile(r"^(.+)-\d{8}\.\d{6}-\d+$")


def join_url(*parts: str) -> str:
    """Join URL parts, dropping empty parts and duplicate boundary slashes."""
    return "/".join(part.strip("/") for part in parts if part)


def metadata_url(base_url: str, request: MavenArtifactRequest) -> str:
    """Return the Maven metadata URL for the request version."""
    return join_url(base_url, request.group_path, request.artifact_id, request.version, METADATA_FILENAME)


def artifact_urls(base_url: str, request: MavenArtifactRequest, resolved_version: str | None = None) -> list[str]:
    """Return the candidate artifact URLs for one repository, in probe order."""
    if resolved_version is not None:
        return [join_url(base_url, request.group_path, request.artifact_id, request.version, f"{request.artifact_id}-{resolved_version}.{ARTIFACT_EXTENSION}")]
    match = TIMESTAMPED_VERSION_PATTERN.match(request.version)
    folders = [f"{match.group(1)}-SNAPSHOT", request.version] if match else [request.version]
    return [join_url(base_url, request.group_path, request.artifact_id, folder, f"{request.artifact_id}-{request.version}.{ARTIFACT_EXTENSION}") for folder in folders]


def resolve_snapshot_version(metadata: bytes, base_version: str) -> str | None:
    """Return the JSON snapshot version from Maven metadata, or None when absent."""
    try:
        root = ElementTree.fromstring(metadata)
    except ElementTree.ParseError:
        return None
    for node in root.findall(".//snapshotVersions/snapshotVersion"):
        classifier = node.findtext("classifier", default="")
        extension = node.findtext("extension", default="")
        value = node.findtext("value")
        if classifier == "" and extension == ARTIFACT_EXTENSION and value:
            return value
    timestamp = root.findtext("./versioning/snapshot/timestamp")
    build_number = root.findtext("./versioning/snapshot/buildNumber")
    if timestamp and build_number:
        return f"{base_version}-{timestamp}-{build_number}"
    return None
