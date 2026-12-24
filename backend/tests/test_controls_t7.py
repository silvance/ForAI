"""Threat T7 (an answer that rests on less than it seems to): the size of a batch request.

The row numbers (T7.6b) are those of the security review's table of controls."""

from __future__ import annotations

import json
from pathlib import Path


def test_t7_6b_a_batch_request_is_made_for_the_smaller_of_the_two_windows(env, fake, tmp_path: Path) -> None:
    """T7.6b: a model built with a smaller context window than the configured one is asked
    for its own, records are packed for that, and the run says so. A server does not give
    a model more than it was built with; the rest of the prompt would be lost."""
    own, configured = 4096, 32_768
    fake.model_context_length = own
    fake.reply = lambda messages: json.dumps({"records": []})
    env.use_models(fake, num_ctx=configured)
    path = tmp_path / "x.csv"
    path.write_text("text\n" + "".join(f"note {n} {'pallet ' * 170}\n" for n in range(20)),
                    encoding="utf-8", newline="\n")
    case = env.make_case()
    env.ingest(case, path)
    fake.requests.clear()
    env.ok(env.client.post(f"/api/cases/{case}/entities/suggest-names", json={}), 202)
    env.wait_jobs(case)
    sent = [body for target, body in fake.requests if target == "/api/chat"]
    assert {body["options"]["num_ctx"] for body in sent} == {own}
    # The words of the records alone are at least a token each: they, and the room for the
    # reply, fit the model's own window.
    words = [body["messages"][-1]["content"].count("pallet ") for body in sent]
    assert all(170 <= n <= own - body["options"]["num_predict"] for n, body in zip(words, sent, strict=True))
    runs = env.ok(env.client.get(f"/api/cases/{case}/ai-runs"))["runs"]
    assert len(runs) == len(sent)
    for run in runs:
        warnings = env.ok(env.client.get(f"/api/cases/{case}/ai-runs/{run['id']}"))["warnings"]
        assert any(f"({configured} tokens) is larger than this model's own ({own}); {own} was used" in w
                   for w in warnings), warnings
