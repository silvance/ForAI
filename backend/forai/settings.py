"""Runtime settings stored in the registry database and editable from the UI."""

from __future__ import annotations

import json
import sqlite3
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from forai.util import canonical_json, utc_now

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"


class ExaminerProfile(BaseModel):
    name: str = Field(default="", max_length=200)
    examiner_id: str = Field(default="", max_length=100)
    organization: str = Field(default="", max_length=200)

    @property
    def is_set(self) -> bool:
        return bool(self.name.strip() and self.examiner_id.strip())


class InferenceSettings(BaseModel):
    provider: Literal["ollama", "openai_compatible"] = "ollama"
    base_url: str = DEFAULT_OLLAMA_URL
    api_key: str = Field(default="", max_length=500)  # only for local OpenAI-compatible servers
    chat_model: str = Field(default="", max_length=300)
    embedding_model: str = Field(default="", max_length=300)
    vision_model: str = Field(default="", max_length=300)   # the model that is given pictures
    num_ctx: int = Field(default=8192, ge=1024, le=1_048_576)
    max_output_tokens: int = Field(default=1024, ge=64, le=65_536)
    temperature: float = Field(default=0.1, ge=0.0, le=2.0)
    seed: int | None = 0
    think: bool | None = None  # None = model default
    keep_alive: str = Field(default="10m", max_length=20)
    connect_timeout_s: float = Field(default=5.0, gt=0, le=120)
    request_timeout_s: float = Field(default=600.0, gt=0, le=7200)
    # How long a job waits for a model server that cannot be asked - away, restarting, busy -
    # before the request counts as failed. 0: not at all.
    wait_for_server_s: float = Field(default=120.0, ge=0, le=3600)
    embed_batch_size: int = Field(default=32, ge=1, le=512)
    embed_document_prefix: str = Field(default="", max_length=200)
    embed_query_prefix: str = Field(default="", max_length=200)
    retrieval_top_k: int = Field(default=8, ge=1, le=50)
    history_turns: int = Field(default=2, ge=0, le=10)
    # Answers generated at the same time. More than the endpoint can serve at once only
    # queues them there, where they cannot be seen or cancelled individually.
    max_concurrent_generations: int = Field(default=2, ge=1, le=16)

    @field_validator("base_url")
    @classmethod
    def _strip_url(cls, value: str) -> str:
        return value.strip().rstrip("/")


_MODELS: dict[str, type[BaseModel]] = {"examiner": ExaminerProfile, "inference": InferenceSettings}


def load(conn: sqlite3.Connection, key: str) -> BaseModel:
    model = _MODELS[key]
    row = conn.execute("SELECT value_json FROM settings WHERE key = ?", (key,)).fetchone()
    if row is None:
        return model()
    return model.model_validate(json.loads(row["value_json"]))


def save(conn: sqlite3.Connection, key: str, value: BaseModel) -> None:
    conn.execute(
        "INSERT INTO settings (key, value_json, updated_at) VALUES (?, ?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json,"
        " updated_at = excluded.updated_at",
        (key, canonical_json(value.model_dump()), utc_now()),
    )


def load_examiner(conn: sqlite3.Connection) -> ExaminerProfile:
    return load(conn, "examiner")  # type: ignore[return-value]


def load_inference(conn: sqlite3.Connection) -> InferenceSettings:
    return load(conn, "inference")  # type: ignore[return-value]
