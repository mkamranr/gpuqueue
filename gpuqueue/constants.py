"""Package-wide constants that are not user-configurable."""

from pathlib import Path
from typing import Final

API_PREFIX: Final = "/api/v1"

DEFAULT_HOST: Final = "127.0.0.1"
DEFAULT_PORT: Final = 8765

ENV_PREFIX: Final = "GPUQUEUE_"
ENV_CONFIG_PATH: Final = "GPUQUEUE_CONFIG"
ENV_NESTED_DELIMITER: Final = "__"

DEFAULT_CONFIG_PATH: Final = Path("~/.config/gpuqueue/config.yaml")
DEFAULT_DATABASE_URL: Final = "sqlite:///~/.local/share/gpuqueue/gpuqueue.db"
DEFAULT_API_KEY_FILE: Final = Path("~/.local/share/gpuqueue/api_key")
DEFAULT_LOG_DIRECTORY: Final = Path("~/.local/share/gpuqueue/logs")
DEFAULT_WORKER_CREDENTIALS_FILE: Final = Path("~/.config/gpuqueue/worker.json")
DEFAULT_WORKER_STATE_DIRECTORY: Final = Path("~/.local/share/gpuqueue/worker")

MAX_JOB_NAME_LENGTH: Final = 200
MAX_GROUP_LENGTH: Final = 64
MAX_GPUS_PER_JOB: Final = 64
MAX_GPU_UUID_LENGTH: Final = 96
MAX_WORKER_NAME_LENGTH: Final = 64
MAX_KEY_NAME_LENGTH: Final = 64
MAX_REQUEST_ID_LENGTH: Final = 64
MAX_COMMAND_BYTES: Final = 128 * 1024
MAX_ENVIRONMENT_BYTES: Final = 64 * 1024
MAX_METADATA_BYTES: Final = 16 * 1024
MAX_PROGRESS_MESSAGE_LENGTH: Final = 500

DEFAULT_PAGE_SIZE: Final = 50
MAX_PAGE_SIZE: Final = 500

DEFAULT_LOG_BYTES: Final = 64 * 1024
MAX_LOG_BYTES: Final = 1024 * 1024
MAX_TAIL_LINES: Final = 10_000

MAX_IDEMPOTENCY_KEY_LENGTH: Final = 255

PAUSED_EXIT_CODE: Final = 75
"""How a program says that it has saved its work as requested and wants to be started again.

This is ``EX_TEMPFAIL``, which rarely means anything else. ``integrations.job`` repeats it.
"""

PROGRESS_EVENT_INTERVAL_SECONDS: Final = 10
"""Progress is always stored, but added to the event log at most this often."""
