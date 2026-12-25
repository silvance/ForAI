"""Static configuration, read once at start-up from a TOML file and the environment.

Security-relevant options (bind address, inference endpoint policy, import roots) live
here on purpose: they cannot be changed through the API or the UI.
"""

from __future__ import annotations

import difflib
import ipaddress
import os
import re
import ssl
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path

DEFAULT_PORT = 8765


class ConfigError(ValueError):
    """Something in the configuration that the workbench does not start with. The message
    is one sentence or two for the person starting it: what is wrong, and where."""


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
    # Use by several examiners (DECISIONS.md D-34). Off: one examiner, on this machine.
    accounts: bool = False
    # Certificate and private key (PEM files) for HTTPS. Required to listen on an address
    # that is not loopback. The workbench does not make them.
    tls_certificate: Path | None = None
    tls_key: Path | None = None
    session_idle_minutes: int = 30       # a session unused for this long has ended
    session_hours: int = 12              # and any session after this long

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


def is_loopback(host: str) -> bool:
    """Whether a listening address or a client's address is this machine itself."""
    name = host.strip().lower().strip("[]")
    if name == "localhost":
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return bool((mapped or address).is_loopback)


def reachable_here(host: str) -> str | None:
    """The address, as it is written in a browser, under which a server listening on
    ``host`` is reached from its own machine over loopback; None when nothing listens
    there."""
    name = host.strip().lower().strip("[]")
    if name in ("0.0.0.0", ""):  # noqa: S104 - compared, not listened on
        return "127.0.0.1"
    if name == "::":            # Python listens for IPv6 alone then, so not on 127.0.0.1
        return "[::1]"
    if not is_loopback(host):
        return None
    return f"[{name}]" if ":" in name else name


def _unusable(certificate: Path, key: Path) -> str | None:
    """Why this pair cannot be used for HTTPS, found by loading it as the server would."""
    try:
        # A password would be asked for on a console that nobody may be looking at.
        ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER).load_cert_chain(certificate, key, password=lambda: "")
    except (OSError, ValueError) as exc:           # ssl.SSLError is an OSError
        reason = getattr(exc, "reason", None) or (exc.strerror if isinstance(exc, PermissionError) else None)
        why = f" ({reason})" if reason else ""
        return (f"The certificate {certificate} and the key {key} cannot be used for HTTPS{why}: both "
                "have to be PEM files that belong together, and the key must not be protected by a "
                "password.")
    return None


def start_refusal(config: AppConfig) -> str | None:
    """Why the server must not start with this configuration: one sentence for the person
    starting it, or None. Checked by ``python -m forai`` and again by ``create_app``.

    It judges the configuration. Another program that serves the application on an address
    the configuration does not name is not found here; the request guard refuses what
    comes from another machine then (forai/security.py)."""
    if config.tls_certificate is None and config.tls_key is None:
        pass
    elif config.tls_certificate is None or config.tls_key is None:
        return "tls_certificate and tls_key belong together: set both, or neither."
    else:
        for path in (config.tls_certificate, config.tls_key):
            if not path.is_file():
                return f"The file {path} named for HTTPS does not exist."
        if (unusable := _unusable(config.tls_certificate, config.tls_key)) is not None:
            return unusable
    if is_loopback(config.host):
        return None
    if not config.accounts:
        return (f"The address {config.host} can be reached from other machines, and without accounts "
                "anyone who reaches it could read and change every case. Set host to 127.0.0.1, or "
                "switch accounts on (accounts = true) and set tls_certificate and tls_key.")
    if config.tls_certificate is None:
        return (f"The address {config.host} can be reached from other machines, and without HTTPS "
                "passwords and case data would cross the network unprotected. Set tls_certificate and "
                "tls_key to a certificate and its private key (PEM files).")
    return None


def said(value: object, limit: int = 120) -> str:
    """What somebody wrote, on one line and without characters that a console acts on."""
    text = "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in str(value))
    return text if len(text) <= limit else text[:limit] + "..."


def _as_hosts(value: object) -> list[str]:
    """Names for ``allowed_hosts``. In one text they are separated by ``;`` or by what
    separates a list on this machine (``:`` outside Windows), but never inside the brackets
    of an IPv6 address; one that was written without brackets is given them, because that
    is how a browser sends it."""
    if isinstance(value, str):
        parts = []
        for part in value.split(";"):
            parts += [part] if _is_ipv6(part) else re.findall(
                rf"(?:\[[^\]]*\]|[^{re.escape(os.pathsep)}])+", part)
    else:
        parts = [str(v) for v in (value or [])]  # type: ignore[union-attr]
    names = [part.strip() for part in parts if part.strip()]
    return [f"[{name}]" if _is_ipv6(name) else name for name in names]


def _is_ipv6(text: str) -> bool:
    try:
        ipaddress.IPv6Address(text.strip())
    except ValueError:
        return False
    return True


def load_config(path: Path | None = None, env: dict[str, str] | None = None) -> AppConfig:
    """Load configuration. Precedence: environment > TOML file > defaults.

    A key the workbench does not know and a value it cannot use raise ``ConfigError``:
    nothing that was written is left out or changed silently. An unknown ``FORAI_...``
    variable cannot be told from one that a script uses for itself, and is not refused."""
    env = dict(os.environ if env is None else env)
    raw: dict[str, object] = {}
    cfg_path = path or (Path(env["FORAI_CONFIG"]) if env.get("FORAI_CONFIG") else None)
    if cfg_path is None and Path("forai.toml").is_file():
        cfg_path = Path("forai.toml")
    if cfg_path is not None:
        with open(cfg_path, "rb") as fh:
            raw = tomllib.load(fh)
        known = [f.name for f in fields(AppConfig)]
        for key in raw:
            if key not in known:
                near = difflib.get_close_matches(key.lower(), known, n=1)
                meant = f"; {near[0]} was probably meant" if near else ""
                raise ConfigError(f"The configuration file {said(cfg_path, 400)} has a key that does not "
                                  f"exist, {said(key)}{meant}. Correct or remove it.")

    def pick(key: str, default: object) -> object:
        env_key = f"FORAI_{key.upper()}"
        if env_key in env:
            return env[env_key]
        return raw.get(key, default)

    def where(key: str) -> str:
        """The setting as it was given: the variable, or the key and the file."""
        env_key = f"FORAI_{key.upper()}"
        return env_key if env_key in env else f"{key} in {said(cfg_path, 400)}"

    def whole(key: str, value: object, low: int, high: int | None) -> int:
        allowed = f"{low} to {high}" if high is not None else f"at least {low}"
        try:
            if isinstance(value, bool | float):
                raise ValueError
            number = int(str(value))
        except ValueError:
            raise ConfigError(f"The value of {where(key)} is not a whole number: {said(value)} "
                              f"(permitted: {allowed}).") from None
        if number < low or (high is not None and number > high):
            raise ConfigError(f"The value of {where(key)} is outside its limits: {said(value)} "
                              f"(permitted: {allowed}).")
        return number

    def switch(key: str, value: object) -> bool:
        if isinstance(value, bool):
            return value
        word = str(value).strip().lower()
        if word in {"1", "true", "yes", "on"}:
            return True
        if word in {"", "0", "false", "no", "off"}:
            return False
        raise ConfigError(f"The value of {where(key)} is neither true nor false: {said(value)}.")

    def as_list(value: object) -> list[str]:
        if isinstance(value, str):
            return [p for p in value.split(os.pathsep) if p]
        return [str(v) for v in (value or [])]  # type: ignore[union-attr]

    def as_path(value: object) -> Path | None:
        return Path(str(value)).expanduser().resolve() if value else None

    data_dir = Path(str(pick("data_dir", "forai-data"))).expanduser().resolve()
    dist = pick("frontend_dist", "")
    default_dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    frontend_dist = Path(str(dist)).resolve() if dist else default_dist
    return AppConfig(
        data_dir=data_dir,
        host=str(pick("host", "127.0.0.1")),
        port=whole("port", pick("port", DEFAULT_PORT), 1, 65535),
        allowed_hosts=tuple(_as_hosts(pick("allowed_hosts", ["127.0.0.1", "localhost", "[::1]"]))),
        allow_lan_inference=switch("allow_lan_inference", pick("allow_lan_inference", False)),
        allow_public_inference=switch("allow_public_inference", pick("allow_public_inference", False)),
        import_roots=tuple(
            Path(p).expanduser().resolve() for p in as_list(pick("import_roots", []))
        ),
        max_concurrent_jobs=whole("max_concurrent_jobs", pick("max_concurrent_jobs", 2), 1, None),
        import_cache_mb=whole("import_cache_mb", pick("import_cache_mb", 256), 0, 65536),
        import_wal_mb=whole("import_wal_mb", pick("import_wal_mb", 256), 0, 65536),
        max_upload_bytes=whole("max_upload_bytes", pick("max_upload_bytes", 64 * 1024**3), 1, None),
        frontend_dist=frontend_dist if frontend_dist.is_dir() else None,
        extra_importer_modules=tuple(as_list(pick("extra_importer_modules", []))),
        accounts=switch("accounts", pick("accounts", False)),
        tls_certificate=as_path(pick("tls_certificate", "")),
        tls_key=as_path(pick("tls_key", "")),
        session_idle_minutes=whole("session_idle_minutes", pick("session_idle_minutes", 30), 1, 24 * 60),
        session_hours=whole("session_hours", pick("session_hours", 12), 1, 7 * 24),
    )
