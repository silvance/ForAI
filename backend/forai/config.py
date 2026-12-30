"""Static configuration, read once at start-up from a TOML file and the environment.

Security-relevant options (bind address, inference endpoint policy, import roots) live
here on purpose: they cannot be changed through the API or the UI.
"""

from __future__ import annotations

import base64
import difflib
import functools
import hashlib
import ipaddress
import os
import re
import ssl
import sys
import tomllib
import unicodedata
from collections.abc import Callable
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
    # A PEM file with the certificate of the laboratory's certificate authority (or the
    # certificate of the inference server itself). Set: an https:// inference endpoint has
    # to show a certificate that this file vouches for, and no other authority counts.
    # Unset: the public authorities that came with the workbench, which have issued no
    # certificate for a machine of an isolated network.
    inference_ca_file: Path | None = None
    # The workbench starts the Ollama server on this machine itself, where the endpoint in
    # Settings is Ollama's at an address of this machine and nothing answers there, and ends
    # it when it ends itself (DECISIONS.md D-41). Off: it starts no program.
    start_ollama: bool = False
    # With start_ollama: the program to start, where it is not found in a folder of PATH;
    # and the folder of models the started server is to use, where it is not Ollama's usual one.
    ollama_program: Path | None = None
    ollama_models: Path | None = None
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


def own_interface() -> Path:
    """Where the built user interface lies that came with this program: beside the source,
    or among the files of ForAI.exe (exe/build.py puts it there)."""
    packed = getattr(sys, "_MEIPASS", None)
    base = Path(packed) if packed else Path(__file__).resolve().parents[2]
    return base / "frontend" / "dist"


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
        return (f"The certificate {said(certificate, 400)} and the key {said(key, 400)} cannot be used "
                f"for HTTPS{said(why)}: both "
                "have to be PEM files that belong together, and the key must not be protected by a "
                "password.")
    return None


# What a file of certificate authorities may weigh: a handful of certificates is a few
# kilobytes, and the file is read whole at the start.
MAX_AUTHORITY_BYTES = 1024 * 1024
_BEGIN, _DASHES = b"-----BEGIN ", b"-----"
_CERTIFICATE = (b"CERTIFICATE", b"X509 CERTIFICATE")


@dataclass(frozen=True)
class Trust:
    """What an https:// inference endpoint is checked against: the file as it was read,
    once, and the hash of exactly those bytes."""

    file: Path
    sha256: str
    context: ssl.SSLContext


def _certificates(data: bytes) -> list[bytes] | str:
    """The certificates of a PEM file, each as its bytes, or why the file gives none.

    Read here and not by the library: it would ask for a password on a console that
    nobody may be looking at where a block says it is encrypted, stop at the first
    letter outside ASCII in a note beside a certificate, and say of every failure that
    there was no certificate. One pass over the file, whatever it holds."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"-\x00-\x00-\x00" in data or b"\x00-\x00-\x00-" in data:
        return ("it is saved as UTF-16, as Windows PowerShell writes a file with > or Out-File; save "
                "it as plain text")
    found: list[bytes] = []
    at = 0
    while (begin := data.find(_BEGIN, at)) != -1:
        named = data.find(_DASHES, begin + len(_BEGIN))
        kind = data[begin + len(_BEGIN):named] if named != -1 else b""
        if b"PRIVATE KEY" in kind:
            return "it holds a private key, which belongs on no workstation: the file takes certificates only"
        if kind not in _CERTIFICATE:
            return "it holds something that is no certificate"
        closing = b"-----END " + kind + _DASHES
        end = data.find(closing, named)
        if end == -1:
            return "a certificate in it is damaged"
        try:
            # validate: a line that is no base64 - a header that calls the block encrypted,
            # for one - is refused, not skipped.
            found.append(base64.b64decode(b"".join(data[named + len(_DASHES):end].split()), validate=True))
        except ValueError:
            return "a certificate in it is damaged"
        at = end + len(closing)
    return found or "no certificate could be read from it"


@functools.lru_cache(maxsize=8)
def authority(file: Path) -> Trust:
    """The certificates of ``file`` as the only ones an inference endpoint is checked
    against. ``ConfigError`` with one sentence where the file cannot be used for that.

    Read once for a path: the file is part of the configuration, and what the workbench
    trusts must not change under a running server because a file was replaced."""
    def refused(why: str) -> ConfigError:
        return ConfigError(f"The file {said(file, 400)} named by inference_ca_file cannot be used to "
                           f"check the inference server's certificate ({why}): it has to be a PEM "
                           "file with the certificate of the laboratory's certificate authority, or "
                           "with the server's own certificate.")
    try:
        if not file.is_file():
            raise refused("there is no such file")
        with file.open("rb") as handle:
            data = handle.read(MAX_AUTHORITY_BYTES + 1)
    except OSError as exc:              # a folder this account may not enter, a name too long
        raise refused(said(exc.strerror or type(exc).__name__)) from exc
    if len(data) > MAX_AUTHORITY_BYTES:
        raise refused(f"it is larger than {MAX_AUTHORITY_BYTES // 1024} KiB")
    certificates = _certificates(data)
    if isinstance(certificates, str):
        raise refused(certificates)
    # The context is made by hand and not by ``ssl.create_default_context``: that one
    # loads the machine's own store and every public authority when it is given nothing,
    # and an empty file is nothing - it was trusted as "everybody" before this was tried.
    # Made by hand it also checks alike under every Python: the name is compared, a
    # certificate is required, and a certificate that stands in the file itself is enough
    # (the server's own, where a laboratory has no authority of its own).
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    try:
        for certificate in certificates:        # one by one: a damaged one is not passed over
            context.load_verify_locations(cadata=certificate)
    except (TypeError, ValueError, OSError) as exc:     # ssl.SSLError is an OSError
        raise refused("a certificate in it is damaged") from exc
    if not context.cert_store_stats().get("x509") or not context.check_hostname \
            or context.verify_mode is not ssl.CERT_REQUIRED:
        raise refused("no certificate could be read from it")
    return Trust(file=file, sha256=hashlib.sha256(data).hexdigest(), context=context)


def inference_trust(config: AppConfig) -> Trust | None:
    """What the configuration says an https:// inference endpoint is checked against; None
    where it names no file, and the public authorities are used."""
    return authority(config.inference_ca_file) if config.inference_ca_file is not None else None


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
            try:
                there = path.is_file()
            except OSError as exc:              # a folder this account may not enter, a name too long
                return (f"The file {said(path, 400)} named for HTTPS cannot be read "
                        f"({said(exc.strerror or type(exc).__name__)}).")
            if not there:
                return f"The file {said(path, 400)} named for HTTPS does not exist."
        if (unusable := _unusable(config.tls_certificate, config.tls_key)) is not None:
            return unusable
    if config.inference_ca_file is not None:
        try:
            authority(config.inference_ca_file)
        except ConfigError as exc:
            return str(exc)
    if (wrong := _ollama_refusal(config)) is not None:
        return wrong
    if is_loopback(config.host):
        return None
    if not config.accounts:
        return (f"The address {said(config.host)} can be reached from other machines, and without accounts "
                "anyone who reaches it could read and change every case. Set host to 127.0.0.1, or "
                "switch accounts on (accounts = true) and set tls_certificate and tls_key.")
    if config.tls_certificate is None:
        return (f"The address {said(config.host)} can be reached from other machines, and without HTTPS "
                "passwords and case data would cross the network unprotected. Set tls_certificate and "
                "tls_key to a certificate and its private key (PEM files).")
    return None


def _ollama_refusal(config: AppConfig) -> str | None:
    """What is wrong with the settings for starting Ollama, as a sentence."""
    for key, value in (("ollama_program", config.ollama_program), ("ollama_models", config.ollama_models)):
        if value is None:
            continue
        if not config.start_ollama:
            return (f"{key} is set, but the workbench starts no program unless start_ollama is on. Set "
                    f"start_ollama = true, or remove {key}.")
        try:
            there = value.is_file() if key == "ollama_program" else value.is_dir()
        except OSError as exc:
            return (f"The path {said(value, 400)} named by {key} cannot be read "
                    f"({said(exc.strerror or type(exc).__name__)}).")
        if not there:
            return (f"The program {said(value, 400)} named by ollama_program does not exist."
                    if key == "ollama_program" else
                    f"The folder {said(value, 400)} named by ollama_models does not exist; the workbench "
                    "makes no folder for models.")
    return None


def said(value: object, limit: int = 120) -> str:
    """What somebody wrote, on one line and without characters that a console acts on."""
    text = "".join(ch if ch.isprintable() else f"\\u{ord(ch):04x}" for ch in str(value))
    return text if len(text) <= limit else text[:limit] + "..."


# An address or a name to listen on, and a name a browser sends as Host: nothing a console acts
# on, no blank, no port. (An underscore is in the names of Windows machines.)
_HOST = re.compile(r"[0-9A-Za-z_.:\-\[\]%]{0,255}")
_NAME = re.compile(r"[0-9A-Za-z_.\-]{1,255}")


def _host_parts(value: str) -> list[str]:
    """Names for ``allowed_hosts`` given as one text: separated by ``;`` or by what
    separates a list on this machine (``:`` outside Windows), but never inside the brackets
    of an IPv6 address."""
    parts: list[str] = []
    for part in value.split(";"):
        parts += [part] if _is_ipv6(part) else re.findall(
            rf"(?:\[[^\]]*\]|[^{re.escape(os.pathsep)}])+", part)
    return parts


def _as_hosts(parts: list[str]) -> list[str]:
    """An IPv6 address that was written without brackets is given them, because that is how a
    browser sends it."""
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
        written = Path(cfg_path).read_bytes()
        if written[:2] in (b"\xff\xfe", b"\xfe\xff"):
            raise ConfigError(f"The configuration file {said(cfg_path, 400)} is saved as UTF-16 "
                              '("Unicode" in Notepad). Save it as UTF-8.')
        # Notepad and Windows PowerShell put a byte order mark before UTF-8. It says nothing.
        raw = tomllib.loads(written.removeprefix(b"\xef\xbb\xbf").decode("utf-8"))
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

    def text(key: str, value: object) -> str:
        if not isinstance(value, str):
            raise ConfigError(f"The value of {where(key)} is not a text between quotation marks: "
                              f"{said(value)}.")
        return value

    def texts(key: str, value: object, separated: Callable[[str], list[str]]) -> list[str]:
        """A list of texts; in a variable, and where a file gives one text, the parts of it."""
        if isinstance(value, str):
            return [part for part in separated(value) if part]
        if not isinstance(value, list) or not all(isinstance(part, str) for part in value):
            raise ConfigError(f"The value of {where(key)} is not a list of texts between quotation "
                              f"marks: {said(value)}.")
        return [part for part in value if part]

    def folder(key: str, written: str) -> Path:
        try:
            # A NUL or an escape is no path and not for a console. Nothing else is refused: a
            # folder may be named with a wide space, or with a character newer than this Python.
            if any(unicodedata.category(ch) == "Cc" for ch in written):
                raise ValueError
            return Path(written).expanduser().resolve()
        except (OSError, RuntimeError, ValueError) as exc:    # also: no such user for ~name
            raise ConfigError(f"The value of {where(key)} is not a path this machine can use: "
                              f"{said(written)}.") from exc

    def as_path(key: str, value: object) -> Path | None:
        written = text(key, value)
        return folder(key, written) if written else None

    host = text("host", pick("host", "127.0.0.1")).strip()
    if not _HOST.fullmatch(host):
        raise ConfigError(f"The value of {where('host')} is not an address or a name of this machine: "
                          f"{said(host)}.")
    hosts = _as_hosts(texts("allowed_hosts", pick("allowed_hosts", ["127.0.0.1", "localhost", "[::1]"]),
                            _host_parts))
    for name in hosts:
        if not (_NAME.fullmatch(name) or (name.startswith("[") and _is_ipv6(name[1:-1]))):
            raise ConfigError(
                f"The value of {where('allowed_hosts')} has a name that no browser sends: {said(name)}. "
                "A name is written without a port and without a path, with the letters a to z, digits, "
                "'-', '_' and '.' (a name with other letters in the form that begins with xn--), or is "
                "an IP address.")
    if not hosts:
        raise ConfigError(f"The value of {where('allowed_hosts')} names no host, so the workbench would "
                          "answer nobody. Name at least 127.0.0.1.")
    data_dir = folder("data_dir", text("data_dir", pick("data_dir", "forai-data")) or "forai-data")
    dist = text("frontend_dist", pick("frontend_dist", ""))
    default_dist = own_interface()
    frontend_dist = folder("frontend_dist", dist) if dist else default_dist
    if dist and not frontend_dist.is_dir():
        raise ConfigError(f"The folder {said(frontend_dist, 400)} named by {where('frontend_dist')} does "
                          "not exist. Correct it, or remove the setting to use the interface that came "
                          "with the workbench.")
    return AppConfig(
        data_dir=data_dir,
        host=host,
        port=whole("port", pick("port", DEFAULT_PORT), 1, 65535),
        allowed_hosts=tuple(hosts),
        allow_lan_inference=switch("allow_lan_inference", pick("allow_lan_inference", False)),
        allow_public_inference=switch("allow_public_inference", pick("allow_public_inference", False)),
        import_roots=tuple(folder("import_roots", part) for part in
                           texts("import_roots", pick("import_roots", []), lambda t: t.split(os.pathsep))),
        max_concurrent_jobs=whole("max_concurrent_jobs", pick("max_concurrent_jobs", 2), 1, None),
        import_cache_mb=whole("import_cache_mb", pick("import_cache_mb", 256), 0, 65536),
        import_wal_mb=whole("import_wal_mb", pick("import_wal_mb", 256), 0, 65536),
        max_upload_bytes=whole("max_upload_bytes", pick("max_upload_bytes", 64 * 1024**3), 1, None),
        frontend_dist=frontend_dist if frontend_dist.is_dir() else None,
        extra_importer_modules=tuple(texts("extra_importer_modules", pick("extra_importer_modules", []),
                                           lambda t: t.split(os.pathsep))),
        accounts=switch("accounts", pick("accounts", False)),
        tls_certificate=as_path("tls_certificate", pick("tls_certificate", "")),
        tls_key=as_path("tls_key", pick("tls_key", "")),
        inference_ca_file=as_path("inference_ca_file", pick("inference_ca_file", "")),
        start_ollama=switch("start_ollama", pick("start_ollama", False)),
        ollama_program=as_path("ollama_program", pick("ollama_program", "")),
        ollama_models=as_path("ollama_models", pick("ollama_models", "")),
        session_idle_minutes=whole("session_idle_minutes", pick("session_idle_minutes", 30), 1, 24 * 60),
        session_hours=whole("session_hours", pick("session_hours", 12), 1, 7 * 24),
    )
