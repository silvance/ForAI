"""An https:// inference endpoint and the certificate authority the configuration names.

A model server on another machine of a laboratory's network is reached over HTTPS only
through something that encrypts in front of it, with a certificate of the laboratory's
own making. ``inference_ca_file`` names what vouches for that certificate, and nothing
else is trusted then. The certificates here were made for these tests and vouch for
nothing: an authority, a certificate it issued for 127.0.0.1, one it issued for another
address, and an authority that issued neither.
"""

from __future__ import annotations

import hashlib
import ssl
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import BASE_URL, EXAMINER, LOCAL, Env, build_env
from fake_inference import FakeInference
from fastapi.testclient import TestClient

from forai import config as configuration
from forai.config import ConfigError, authority, load_config, start_refusal
from forai.inference import base as inference_base
from forai.inference.base import InferenceError, Timeouts
from forai.inference.ollama import OllamaProvider
from forai.inference.openai_compat import OpenAICompatibleProvider

TLS = Path(__file__).parent / "data" / "tls"
AUTHORITY = TLS / "test_only_authority.pem"
OTHER = TLS / "test_only_other_authority.pem"
SERVED = TLS / "test_only_served.pem"                # issued by AUTHORITY for 127.0.0.1
ELSEWHERE = TLS / "test_only_served_elsewhere.pem"   # issued by AUTHORITY for another address
KEY = TLS / "test_only_served_key.pem"
REFUSED = "its certificate was not accepted"


@pytest.fixture()
def serving() -> Iterator[Any]:
    """Starts model servers that answer over HTTPS with a given certificate."""
    started: list[FakeInference] = []

    def start(certificate: Path = SERVED) -> FakeInference:
        fake = FakeInference()
        fake.start(tls=(certificate, KEY))
        started.append(fake)
        return fake

    yield start
    for fake in started:
        fake.stop()


def running(tmp_path: Path, **config: Any) -> tuple[TestClient, Any, Any]:
    app, cfg = build_env(tmp_path, **config)
    return TestClient(app, base_url=BASE_URL, headers={"X-ForAI-Request": "1"}, client=LOCAL), app, cfg


def provider(url: str, file: Path | None, kind: type = OllamaProvider) -> Any:
    return kind(url, Timeouts(connect=5, read=10), verify=authority(file).context if file else True)


def test_the_application_reaches_a_server_whose_certificate_the_named_authority_issued(
        tmp_path, serving, synthetic_dir) -> None:
    fake = serving()
    client, app, cfg = running(tmp_path, inference_ca_file=AUTHORITY)
    with client:
        env = Env(client=client, state=app.state.forai, config=cfg, tmp=tmp_path)
        env.ok(client.put("/api/settings/examiner", json=EXAMINER))
        assert fake.url.startswith("https://")
        tested = env.ok(client.post("/api/inference/test", json={"base_url": fake.url}))
        assert tested["ok"] is True and tested["models"] > 0, tested
        env.use_models(fake)

        status = env.ok(client.get("/api/status"))
        assert status["inference"]["ok"] is True and status["inference"]["encrypted"] is True
        # The page can say which file is trusted and what was read from it at the start.
        assert status["policy"]["inference_ca"] == {
            "file": str(AUTHORITY), "sha256": hashlib.sha256(AUTHORITY.read_bytes()).hexdigest()}

        # Not the connection test alone: records go to the model and an answer comes back,
        # through the clients a job and a question use.
        case = env.make_case()
        env.ingest(case, synthetic_dir / "messages.csv")
        assert env.embed(case)["status"] == "complete"
        answer = env.chat(case, "Which gate code is mentioned?")
        assert answer["final"]["status"] == "completed", answer["final"]
        assert {"/api/chat", "/api/embed"} <= {path for path, _ in fake.requests}


def test_without_the_setting_the_same_server_is_not_trusted(tmp_path, serving) -> None:
    fake = serving()
    client, _, _ = running(tmp_path)
    with client:
        client.put("/api/settings/examiner", json=EXAMINER)
        before = client.get("/api/status").json()
        # The address saved at first is this machine's own and not an encrypted one.
        assert before["policy"]["inference_ca"] is None and before["inference"]["encrypted"] is False
        tested = client.post("/api/inference/test", json={"base_url": fake.url}).json()
        assert tested["ok"] is False and REFUSED in tested["detail"], tested
        assert "inference_ca_file" in tested["detail"]      # the sentence says what to set


@pytest.mark.parametrize("kind", [OllamaProvider, OpenAICompatibleProvider])
def test_only_what_the_file_vouches_for_is_reached_and_the_refusal_says_why(serving, kind) -> None:
    proper, elsewhere = serving(SERVED), serving(ELSEWHERE)
    expired = serving(TLS / "test_only_served_expired.pem")
    not_yet = serving(TLS / "test_only_served_not_yet.pem")
    assert provider(proper.url, AUTHORITY, kind).health()["ok"] is True
    asked_of_the_proper_one = len(proper.arrived)
    assert asked_of_the_proper_one > 0          # the count below is one that can differ
    authority_, address = "does not vouch for it", "does not name the address"
    date = "machine's date"
    for url, file, why, said in (
            (proper.url, OTHER, "an authority that did not issue it", authority_),
            (proper.url, None, "the public authorities, which did not issue it", authority_),
            (proper.url, TLS / "test_only_certificate.pem", "a certificate that is not the server's",
             authority_),
            (elsewhere.url, AUTHORITY, "the right authority, but a certificate for another address", address),
            (expired.url, AUTHORITY, "the right authority, but a certificate that has run out", date),
            (not_yet.url, AUTHORITY, "the right authority, but a certificate not yet in force", date)):
        asked = provider(url, file, kind)
        health = asked.health()
        assert health["ok"] is False and REFUSED in health["detail"] and said in health["detail"], why
        # One reason is given, not all three.
        assert sum(part in health["detail"] for part in (authority_, address, date)) == 1, why
        with pytest.raises(InferenceError) as err:
            asked.list_models()
        assert err.value.kind == "connection" and said in err.value.message, why
    # Nothing was asked of a server that was not trusted, the proper one included where the
    # file did not vouch for it.
    assert elsewhere.arrived == [] and expired.arrived == [] and not_yet.arrived == []
    assert len(proper.arrived) == asked_of_the_proper_one


def test_the_server_s_own_certificate_in_the_file_is_enough(serving) -> None:
    """A laboratory without an authority of its own puts the server's certificate into the
    file. That certificate is no authority (CA:FALSE, issued by one the file does not
    hold), and whether it is accepted as the end of the chain differed between versions
    of Python until the context said so itself."""
    fake = serving(SERVED)
    assert provider(fake.url, SERVED).health()["ok"] is True
    assert provider(fake.url, ELSEWHERE).health()["ok"] is False     # another certificate, same key


def test_a_file_is_the_only_thing_trusted_and_an_empty_one_is_refused(tmp_path) -> None:
    trusted = authority(AUTHORITY)
    assert trusted.context.cert_store_stats()["x509"] == 1      # not the machine's store beside it
    assert trusted.context.check_hostname
    assert trusted.sha256 == hashlib.sha256(AUTHORITY.read_bytes()).hexdigest()

    # An empty file made the workbench trust every public authority when this was first
    # written: the library reads "no certificates given" as "load the usual ones".
    pem = AUTHORITY.read_bytes()
    body = pem.split(b"-----")[2]
    nothing, damaged = "no certificate could be read", "a certificate in it is damaged"
    for name, content, why in (
            ("empty.pem", b"", nothing), ("blank.pem", b" \n\n", nothing),
            ("words.pem", b"our authority\n", nothing), ("bytes.pem", bytes(range(256)), nothing),
            ("cut.pem", pem[:400], damaged),
            ("second_cut.pem", pem + pem[:400], damaged),           # not: the first one is enough
            ("no_base64.pem", pem.replace(body, b"\n!!!!\n"), damaged),
            ("other_bytes.pem", pem.replace(body, b"\nAAAAAAAA\n"), damaged),
            # A block that calls itself encrypted made the library ask for a password on the
            # console; the start waited there until somebody pressed Enter.
            ("encrypted.pem",
             pem.replace(body, b"\nProc-Type: 4,ENCRYPTED\nDEK-Info: AES-256-CBC,00\n" + body), damaged),
            ("key.pem", KEY.read_bytes(), "it holds a private key"),
            ("with_key.pem", pem + KEY.read_bytes(), "it holds a private key"),
            ("request.pem",
             pem + b"-----BEGIN CERTIFICATE REQUEST-----\nAAAA\n-----END CERTIFICATE REQUEST-----\n",
             "something that is no certificate"),
            # As Windows PowerShell 5.1 writes a file with > or Out-File.
            ("utf16.pem", pem.decode("ascii").encode("utf-16"), "saved as UTF-16"),
            ("utf16_plain.pem", pem.decode("ascii").encode("utf-16-le"), "saved as UTF-16")):
        file = tmp_path / name
        file.write_bytes(content)
        with pytest.raises(ConfigError) as refused:
            authority(file)
        assert "inference_ca_file" in str(refused.value), name
        assert why in str(refused.value) and "\n" not in str(refused.value), name
    with pytest.raises(ConfigError, match="there is no such file"):
        authority(tmp_path / "absent.pem")
    with pytest.raises(ConfigError, match="there is no such file"):
        authority(tmp_path)                                         # a folder
    # Words around a certificate are how such files are often kept, and are read past: in
    # any letters, behind the mark that Windows tools put at the start of a UTF-8 file,
    # with the line ends of Windows.
    noted = tmp_path / "noted.pem"
    noted.write_bytes("\ufeffDie Zertifizierungsstelle des Labors, für einen Test erfunden\r\n".encode()
                      + pem.replace(b"\n", b"\r\n") + "geprüft: nie\r\n".encode())
    assert authority(noted).context.cert_store_stats()["x509"] == 1
    both = tmp_path / "both.pem"
    both.write_bytes(pem + OTHER.read_bytes())
    assert authority(both).context.cert_store_stats()["x509"] == 2


def test_reading_the_file_is_linear_in_its_length(tmp_path) -> None:
    """Many beginnings and no end: each is looked at once, not once for every other."""
    import time

    def taken(count: int) -> float:
        best = 9.0
        for attempt in range(3):
            file = tmp_path / f"many_{count}_{attempt}.pem"
            file.write_bytes(b"-----BEGIN CERTIFICATE-----\nAAAA\n" * count)
            started = time.perf_counter()
            with pytest.raises(ConfigError, match="a certificate in it is damaged"):
                authority(file)
            best = min(best, time.perf_counter() - started)
        return best

    assert taken(30000) < max(taken(7500) * 12, 0.25)


def test_the_limit_on_the_file_at_its_real_value(tmp_path) -> None:
    certificate = AUTHORITY.read_bytes()
    at_limit = tmp_path / "at_limit.pem"
    at_limit.write_bytes(certificate + b"\n" * (configuration.MAX_AUTHORITY_BYTES - len(certificate)))
    assert at_limit.stat().st_size == configuration.MAX_AUTHORITY_BYTES
    assert authority(at_limit).context.cert_store_stats()["x509"] == 1
    over = tmp_path / "over.pem"
    over.write_bytes(at_limit.read_bytes() + b"\n")
    with pytest.raises(ConfigError, match="larger than 1024 KiB"):
        authority(over)


def test_the_key_is_read_from_the_file_and_the_environment_and_a_bad_file_stops_the_start(tmp_path) -> None:
    assert load_config(env={"FORAI_DATA_DIR": str(tmp_path / "d")}).inference_ca_file is None
    by_environment = load_config(env={"FORAI_DATA_DIR": str(tmp_path / "d"),
                                      "FORAI_INFERENCE_CA_FILE": str(AUTHORITY)})
    assert by_environment.inference_ca_file == AUTHORITY.resolve() and start_refusal(by_environment) is None
    toml = tmp_path / "forai.toml"
    # Between single quotes, so that nothing in a Windows path is read as an escape.
    toml.write_text(f"data_dir = 'd'\ninference_ca_file = '{AUTHORITY}'\n", encoding="utf-8")
    assert load_config(toml, env={}).inference_ca_file == AUTHORITY.resolve()

    empty = tmp_path / "empty.pem"
    empty.write_bytes(b"")
    refusal = start_refusal(load_config(env={"FORAI_DATA_DIR": str(tmp_path / "d"),
                                             "FORAI_INFERENCE_CA_FILE": str(empty)}))
    assert refusal and "inference_ca_file" in refusal and "\n" not in refusal
    with pytest.raises(Exception, match="inference_ca_file"):        # and the application does not come up
        build_env(tmp_path, inference_ca_file=empty)


def test_the_file_is_read_once(tmp_path) -> None:
    """What the workbench trusts is part of its configuration: a file replaced under a
    running server changes nothing until the server is started again."""
    file = tmp_path / "authority.pem"
    file.write_bytes(AUTHORITY.read_bytes())
    first = authority(file)
    file.write_bytes(OTHER.read_bytes())
    assert authority(file) is first and first.sha256 == hashlib.sha256(AUTHORITY.read_bytes()).hexdigest()


def test_a_client_cannot_be_told_to_check_nothing() -> None:
    unchecked = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    unchecked.check_hostname = False
    unchecked.verify_mode = ssl.CERT_NONE
    any_name = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    any_name.check_hostname = False                       # a certificate is required, for any address
    for nothing in (False, None, 0, "", "a/file.pem", b"", [], unchecked, any_name):
        for kind in (OllamaProvider, OpenAICompatibleProvider):
            with pytest.raises(ValueError, match="always checked"):
                kind("https://127.0.0.1:1", Timeouts(connect=1, read=1), verify=nothing)
    OllamaProvider("https://127.0.0.1:1", Timeouts(connect=1, read=1), verify=authority(AUTHORITY).context)


def test_the_public_authorities_are_made_once_and_not_for_every_request(fake, monkeypatch) -> None:
    """A client is made for every request, and each made them anew: 0.2 s of every request
    to a model server on Windows, also of one to http://127.0.0.1."""
    made = []
    make = ssl.create_default_context
    monkeypatch.setattr(ssl, "create_default_context", lambda *a, **k: made.append(k) or make(*a, **k))
    inference_base._public_authorities.cache_clear()
    one = OllamaProvider(fake.url, Timeouts(connect=5, read=30))
    other = OpenAICompatibleProvider("https://127.0.0.1:1", Timeouts(connect=1, read=1))
    assert len(made) == 1 and set(made[0]) == {"cafile"}      # the authorities that came with it, no other
    for _ in range(3):
        assert one.list_models() and one.embed("fake-embed:latest", ["a", "b"])
        other._client().close()
    assert len(made) == 1
    third = OllamaProvider(fake.url, Timeouts(connect=1, read=1), verify=True)
    assert one.verify is other.verify is third.verify
    assert one.verify.check_hostname is True and one.verify.verify_mode is ssl.CERT_REQUIRED
    assert one.verify.cert_store_stats()["x509_ca"] > 50
    # A file named in the configuration is still the only thing that is trusted then.
    named = authority(AUTHORITY).context
    assert OllamaProvider(fake.url, Timeouts(connect=1, read=1), verify=named).verify is named
    assert len(made) == 1


def test_a_certificate_file_named_in_the_environment_counts_for_nothing(serving, monkeypatch) -> None:
    fake = serving()
    monkeypatch.setenv("SSL_CERT_FILE", str(AUTHORITY))
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(AUTHORITY))
    health = provider(fake.url, None).health()
    assert health["ok"] is False and REFUSED in health["detail"]
    assert provider(fake.url, AUTHORITY).health()["ok"] is True


def test_an_encrypted_address_of_a_server_that_is_not_says_so(fake) -> None:
    """The address of the model server itself where the encrypting proxy's was meant."""
    not_encrypted = fake.url.replace("http://", "https://")
    health = provider(not_encrypted, AUTHORITY).health()
    assert health["ok"] is False and "does not answer encrypted" in health["detail"], health
    assert REFUSED not in health["detail"]


def test_an_answer_that_is_written_out_ends_at_the_certificate_too(tmp_path, serving, synthetic_dir) -> None:
    """The question's own path to the model server, which is another client than the one
    the connection test uses."""
    fake = serving()
    client, app, cfg = running(tmp_path, inference_ca_file=OTHER)
    with client:
        env = Env(client=client, state=app.state.forai, config=cfg, tmp=tmp_path)
        env.ok(client.put("/api/settings/examiner", json=EXAMINER))
        case = env.make_case()
        env.ingest(case, synthetic_dir / "messages.csv")
        env.force_inference(base_url=fake.url, chat_model="fake-chat:latest")
        asked = client.post(f"/api/cases/{case}/chat", json={"question": "Which gate code is mentioned?"})
        assert REFUSED in asked.text and "ConnectError" not in asked.text, asked.text[:600]
    assert fake.arrived == []
