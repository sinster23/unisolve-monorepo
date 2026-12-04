"""Storage-layer exceptions. Gist transport errors (GitHubGistError) pass through unchanged."""


class StorageError(Exception):
    """Base class for storage errors."""


class InvalidPlatformError(StorageError, ValueError):
    """Platform key cannot be used as a Gist file name."""


class SnapshotCorruptedError(StorageError):
    """A stored platform file is not valid JSON or does not match the snapshot model."""


class GistNotFoundError(StorageError):
    """The Gist does not exist or is not accessible with this token."""


class GistDiscoveryError(StorageError):
    """The snapshot Gist could not be located with certainty; nothing was created."""


class GistCreationError(StorageError):
    """Creating the snapshot Gist failed; no fallback storage is used.""",