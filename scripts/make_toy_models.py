#!/usr/bin/env python3
"""Build two toy GGUF models with RANDOM weights, for protocol tests against a real server.

Why this exists: the workbench's test suite uses a scripted fake inference server, which
cannot show how a real one behaves. Where a real model cannot be had (no access to a
model registry, no GPU), a real Ollama binary can still be made to serve these two files.
Their output is meaningless by construction - random word pieces, random vectors - but
the server's API behaves as it does with any model: streaming, token counts, digests,
capabilities, structured output, cancellation, context-window and input-length limits.

    pip install gguf numpy            # in a scratch environment; not project dependencies
    python scripts/make_toy_models.py <vocab-dir> <output-dir>

<vocab-dir> must hold the vocabulary-only files ``ggml-vocab-llama-spm.gguf`` and
``ggml-vocab-bert-bge.gguf`` from the ``models`` directory of the llama.cpp source
repository (tokenizers without weights). The script writes ``toy-chat.gguf`` (2 048-token
context), ``toy-embed.gguf`` (512-token context, 64 dimensions) and a Modelfile for each:

    ollama create toy-chat  -f <output-dir>/Modelfile.chat
    ollama create toy-embed -f <output-dir>/Modelfile.embed
    python scripts/smoke_ollama.py --chat-model toy-chat:latest \
        --embedding-model toy-embed:latest --num-ctx 2048

Never use these models for anything but testing the plumbing, and never describe a run
with them as a test of answer quality. docs/KNOWN_LIMITATIONS.md records what was run.
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np
from gguf import GGUFReader, GGUFValueType, GGUFWriter, PoolingType

RNG = np.random.default_rng(7)  # fixed: the files, and so their digests, are reproducible
WIDTH, LAYERS, HEADS = 64, 2, 4


def copy_tokenizer(source: Path, writer: GGUFWriter) -> int:
    vocabulary = 0
    for key, field in GGUFReader(source).fields.items():
        if not key.startswith("tokenizer."):
            continue
        value = field.contents()
        kind = field.types[0]
        if key == "tokenizer.ggml.tokens":
            vocabulary = len(value)
        writer.add_key_value(key, value, kind,
                             sub_type=field.types[1] if kind == GGUFValueType.ARRAY else None)
    if not vocabulary:
        raise SystemExit(f"{source} holds no tokenizer")
    return vocabulary


def weights(*shape: int, scale: float = 0.05) -> np.ndarray:
    return (RNG.standard_normal(shape) * scale).astype(np.float32)


def ones(n: int) -> np.ndarray:
    return np.ones(n, dtype=np.float32)


def zeros(n: int) -> np.ndarray:
    return np.zeros(n, dtype=np.float32)


def finish(writer: GGUFWriter) -> None:
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()


def chat_model(vocab_file: Path, out: Path, context: int = 2048) -> None:
    writer = GGUFWriter(out, "llama")
    writer.add_name("toy-random-llama")
    writer.add_context_length(context)
    writer.add_embedding_length(WIDTH)
    writer.add_block_count(LAYERS)
    writer.add_feed_forward_length(WIDTH * 2)
    writer.add_head_count(HEADS)
    writer.add_layer_norm_rms_eps(1e-5)
    writer.add_rope_dimension_count(WIDTH // HEADS)
    writer.add_file_type(0)
    vocabulary = copy_tokenizer(vocab_file, writer)
    writer.add_tensor("token_embd.weight", weights(vocabulary, WIDTH, scale=0.5))
    for i in range(LAYERS):
        writer.add_tensor(f"blk.{i}.attn_norm.weight", ones(WIDTH))
        for part in ("q", "k", "v", "output"):
            writer.add_tensor(f"blk.{i}.attn_{part}.weight", weights(WIDTH, WIDTH))
        writer.add_tensor(f"blk.{i}.ffn_norm.weight", ones(WIDTH))
        writer.add_tensor(f"blk.{i}.ffn_gate.weight", weights(WIDTH * 2, WIDTH))
        writer.add_tensor(f"blk.{i}.ffn_up.weight", weights(WIDTH * 2, WIDTH))
        writer.add_tensor(f"blk.{i}.ffn_down.weight", weights(WIDTH, WIDTH * 2))
    writer.add_tensor("output_norm.weight", ones(WIDTH))
    writer.add_tensor("output.weight", weights(vocabulary, WIDTH, scale=0.5))
    finish(writer)


def embedding_model(vocab_file: Path, out: Path, context: int = 512) -> None:
    writer = GGUFWriter(out, "bert")
    writer.add_name("toy-random-bert")
    writer.add_context_length(context)
    writer.add_embedding_length(WIDTH)
    writer.add_block_count(LAYERS)
    writer.add_feed_forward_length(WIDTH * 2)
    writer.add_head_count(HEADS)
    writer.add_layer_norm_eps(1e-12)
    writer.add_pooling_type(PoolingType.MEAN)
    writer.add_file_type(0)
    vocabulary = copy_tokenizer(vocab_file, writer)
    writer.add_tensor("token_embd.weight", weights(vocabulary, WIDTH, scale=0.5))
    writer.add_tensor("position_embd.weight", weights(context, WIDTH, scale=0.1))
    writer.add_tensor("token_types.weight", weights(2, WIDTH, scale=0.1))
    writer.add_tensor("token_embd_norm.weight", ones(WIDTH))
    writer.add_tensor("token_embd_norm.bias", zeros(WIDTH))
    for i in range(LAYERS):
        for part in ("q", "k", "v", "output"):
            writer.add_tensor(f"blk.{i}.attn_{part}.weight", weights(WIDTH, WIDTH))
            writer.add_tensor(f"blk.{i}.attn_{part}.bias", zeros(WIDTH))
        writer.add_tensor(f"blk.{i}.attn_output_norm.weight", ones(WIDTH))
        writer.add_tensor(f"blk.{i}.attn_output_norm.bias", zeros(WIDTH))
        writer.add_tensor(f"blk.{i}.ffn_up.weight", weights(WIDTH * 2, WIDTH))
        writer.add_tensor(f"blk.{i}.ffn_up.bias", zeros(WIDTH * 2))
        writer.add_tensor(f"blk.{i}.ffn_down.weight", weights(WIDTH, WIDTH * 2))
        writer.add_tensor(f"blk.{i}.ffn_down.bias", zeros(WIDTH))
        writer.add_tensor(f"blk.{i}.layer_output_norm.weight", ones(WIDTH))
        writer.add_tensor(f"blk.{i}.layer_output_norm.bias", zeros(WIDTH))
    finish(writer)


CHAT_MODELFILE = '''FROM ./toy-chat.gguf
TEMPLATE """{{ range .Messages }}{{ .Role }}: {{ .Content }}
{{ end }}assistant: """
PARAMETER num_ctx 2048
'''


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("vocab_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    chat_model(args.vocab_dir / "ggml-vocab-llama-spm.gguf", args.output_dir / "toy-chat.gguf")
    embedding_model(args.vocab_dir / "ggml-vocab-bert-bge.gguf", args.output_dir / "toy-embed.gguf")
    (args.output_dir / "Modelfile.chat").write_text(CHAT_MODELFILE, encoding="utf-8")
    (args.output_dir / "Modelfile.embed").write_text("FROM ./toy-embed.gguf\n", encoding="utf-8")
    print(f"wrote toy-chat.gguf, toy-embed.gguf and their Modelfiles to {args.output_dir}")


if __name__ == "__main__":
    main()
