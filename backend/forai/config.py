"""Static configuration, read once at start-up from a TOML file and the environment.

Security-relevant options (bind address, inference endpoint policy, import roots) live
here on purpose: they cannot be changed through the API or the UI.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PORT = 8765


@dataclass(frozen=True)
class AppConfig:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = DEFAULT_PORT
    # Host header values accepted by the API (without port).
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost", "[::1]")
    # Inference endpoint policy. Loopback is always allowed.
    allow_lan_inference: bool = False
    allow_public_inference: bool = False
    # Directories from which files may be imported by path. Empty = path import disabled.
    import_roots: tuple[Path, ...] = ()
    max_concurrent_jobs: int = 2
    # Memory an import may use to keep pages of the case database at hand, in MiB
    # (0: SQLite's default of about 2 MB). Used as needed, not reserved.
    import_cache_mb: int = 256
    # How large the write-ahead log of a case may grow during an import before it is
    # moved into the database, in MiB (0: SQLite's default of about 4 MB). Moving it is
    # the costly step of an import where flushing to the disk is slow.
    import_wal_mb: int = 256
    # Upper bound for a single uploaded source file or case archive, in bytes.
    max_upload_bytes: int = 64 * 1024**3
    frontend_dist: Path | None = None
    extra_importer_modules: tuple[str, ...] = field(default_factory=tuple)

    @property
    def registry_path(self) -> Path:
        return self.data_dir / "registry.db"

    @property
    def cases_dir(self) -> Path:
        return self.data_dir / "cases"

    @property
    def exports_dir(self) -> Path:
        return self.data_dir / "exports"

    @property
    def tmp_dir(self) -> Path:
        return self.data_dir / "tmp"


def _as_bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def load_config(path: Path | None = None, env: dict[str, str] | None = None) -> AppConfig:
    """Load configuration. Precedence: environment > TOML file > defaults."""
    env = dict(os.environ if env is None else env)
    raw: dict[str, object] = {}
    cfg_path = path or (Path(env["FORAI_CONFIG"]) if env.get("FORAI_CONFIG") else None)
    if cfg_path is None and Path("forai.toml").is_file():
        cfg_path = Path("forai.toml")
    if cfg_path is not None:
        with open(cfg_path, "rb") as fh:
            raw = tomllib.load(fh)

    def pick(key: str, default: object) -> object:
        env_key = f"FORAI_{key.upper()}"
        if env_key in env:
            return env[env_key]
        return raw.get(key, default)

    def as_list(value: object) -> list[str]:
        if isinstance(value, str):
            return [p for p in value.split(os.pathsep) if p]
        return [str(v) for v in (value or [])]  # type: ignore[union-attr]

    data_dir = Path(str(pick("data_dir", "forai-data"))).expanduser().resolve()
    dist = pick("frontend_dist", "")
    default_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    frontend_dist = Path(str(dist)).resolve() if dist else default_dist
    return AppConfig(
        data_dir=data_dir,
        host=str(pick("host", "127.0.0.1")),
        port=int(str(pick("port", DEFAULT_PORT))),
        allowed_hosts=tuple(as_list(pick("allowed_hosts", ["127.0.0.1", "localhost", "[::1]"]))),
        allow_lan_inference=_as_bool(pick("allow_lan_inference", False)),
        allow_public_inference=_as_bool(pick("allow_public_inference", False)),
        import_roots=tuple(
            Path(p).expanduser().resolve() for p in as_list(pick("import_roots", []))
        ),
        max_concurrent_jobs=max(1, int(str(pick("max_concurrent_jobs", 2)))),
        import_cache_mb=min(65536, max(0, int(str(pick("import_cache_mb", 256))))),
        import_wal_mb=min(65536, max(0, int(str(pick("import_wal_mb", 256))))),
        max_upload_bytes=int(str(pick("max_upload_bytes", 64 * 1024**3))),
        frontend_dist=frontend_dist if frontend_dist.is_dir() else None,
        extra_importer_modules=tuple(as_list(pick("extra_importer_modules", []))),
    )
