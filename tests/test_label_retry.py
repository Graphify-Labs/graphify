"""Tests for graphify.llm._label_batch_with_retry — adaptive split-and-retry
on JSON parse failure during community labeling (#1278).
"""
from __future__ import annotations

import json
import re

import pytest

from graphify import llm as llm_mod


def test_label_batch_recovers_via_split_on_invalid_json(monkeypatch):
    """Demonstrates the bug fix.

    The full batch of 4 communities triggers malformed JSON from the LLM.
    The helper splits in half (2+2) and retries each half. Both sub-batches
    succeed. Every community ends up labeled — none silently dropped.
    """
    batch_cids = [42, 99, 137, 201]
    batch_lines = [
        "Community 42: validate_token, get_session",
        "Community 99: create_order, add_to_cart",
        "Community 137: build_graph, cluster_nodes",
        "Community 201: render_route, handle_request",
    ]
    call_count = {"n": 0}

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        """First call (4 communities): returns broken JSON to trigger retry.
        Subsequent calls (<=2 communities): return a clean JSON object
        labeling whatever community IDs appear in the prompt.
        """
        call_count["n"] += 1
        cids_in_prompt = [int(m) for m in re.findall(r"Community (\d+):", prompt)]
        if call_count["n"] == 1:
            return "{this is not valid json, missing quotes"
        return json.dumps({str(cid): f"Label {cid}" for cid in cids_in_prompt})

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    result = llm_mod._label_batch_with_retry(
        batch_cids, batch_lines, backend="gemini", model=None,
    )

    assert result == {42: "Label 42", 99: "Label 99", 137: "Label 137", 201: "Label 201"}
    assert call_count["n"] >= 2


def test_label_batch_recovers_when_json_is_valid_but_incomplete(monkeypatch):
    """A truncated object can salvage valid pairs without covering the batch."""
    batch_cids = [42, 99, 137, 201]
    batch_lines = [f"Community {cid}: node_{cid}" for cid in batch_cids]
    call_count = {"n": 0}

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        call_count["n"] += 1
        cids_in_prompt = [int(m) for m in re.findall(r"Community (\d+):", prompt)]
        if call_count["n"] == 1:
            # The salvage parser can recover these pairs, but the response is
            # incomplete and must still enter the existing split-retry path.
            return '{"42":"Label 42","99":"Label 99","137":"Label 137"'
        return json.dumps({str(cid): f"Label {cid}" for cid in cids_in_prompt})

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    result = llm_mod._label_batch_with_retry(
        batch_cids, batch_lines, backend="gemini", model=None,
    )

    assert result == {cid: f"Label {cid}" for cid in batch_cids}
    assert call_count["n"] == 2


def _labels_for(prompt: str, unparseable: set[int]) -> str:
    """Label every community in ``prompt``; garbage if any id is unparseable."""
    cids_in_prompt = [int(m) for m in re.findall(r"Community (\d+):", prompt)]
    if unparseable & set(cids_in_prompt):
        return "{this is not valid json, missing quotes"
    return json.dumps({str(cid): f"Label {cid}" for cid in cids_in_prompt})


def test_a_missing_id_that_never_parses_keeps_the_labels_already_had(monkeypatch):
    """A truncated reply labels part of the batch; retrying a missing id that
    still won't parse must not discard those labels or ask for them again.

    The nested retry used to run inside the try that guards this batch's own
    parse, so its failure re-split the whole batch (re-requesting 42 and 99)
    and the re-split failed the same way, dropping every label of the batch.
    """
    batch_cids = [42, 99, 137, 201]
    batch_lines = [f"Community {cid}: node_{cid}" for cid in batch_cids]
    prompts: list[list[int]] = []

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        prompts.append([int(m) for m in re.findall(r"Community (\d+):", prompt)])
        if len(prompts) == 1:
            return '{"42":"Label 42","99":"Label 99"'
        return _labels_for(prompt, unparseable={137})

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    result = llm_mod._label_batch_with_retry(
        batch_cids, batch_lines, backend="gemini", model=None,
    )

    assert result == {42: "Label 42", 99: "Label 99", 201: "Label 201"}
    assert prompts == [batch_cids, [137], [201]]


def test_a_half_that_never_parses_does_not_discard_the_other_half(monkeypatch):
    """After a split, one half failing at the base case must not take the
    other half's labels down with it; only the unparseable id stays unlabeled."""
    batch_cids = [42, 99, 137, 201]
    batch_lines = [f"Community {cid}: node_{cid}" for cid in batch_cids]
    prompts: list[list[int]] = []

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        prompts.append([int(m) for m in re.findall(r"Community (\d+):", prompt)])
        if len(prompts) == 1:
            return "{this is not valid json, missing quotes"
        return _labels_for(prompt, unparseable={137})

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    result = llm_mod._label_batch_with_retry(
        batch_cids, batch_lines, backend="gemini", model=None,
    )

    assert result == {42: "Label 42", 99: "Label 99", 201: "Label 201"}
    assert prompts == [batch_cids, [42, 99], [137, 201], [137], [201]]


def test_a_batch_that_never_parses_still_raises(monkeypatch):
    """With nothing labeled anywhere, the parse error still reaches the caller,
    which skips the batch (label_communities)."""
    monkeypatch.setattr(
        llm_mod, "_call_llm", lambda prompt, **_kwargs: "{not json at all",
    )

    with pytest.raises(ValueError):
        llm_mod._label_batch_with_retry(
            [1, 2, 3], ["Community 1: a", "Community 2: b", "Community 3: c"],
            backend="gemini", model=None,
        )


def test_label_batch_retry_keeps_a_safe_output_token_floor(monkeypatch):
    """Split retries must not starve small batches of output tokens (#2086)."""
    token_budgets: list[int] = []
    monkeypatch.delenv("GRAPHIFY_MAX_OUTPUT_TOKENS", raising=False)

    def fake_call_llm(prompt: str, **kwargs) -> str:
        token_budgets.append(kwargs["max_tokens"])
        cids = [int(m) for m in re.findall(r"Community (\d+):", prompt)]
        if len(cids) > 1:
            return "not json"
        return json.dumps({str(cids[0]): f"Label {cids[0]}"})

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    result = llm_mod._label_batch_with_retry(
        [1, 2],
        ["Community 1: auth", "Community 2: billing"],
        backend="gemini",
        model=None,
    )

    assert result == {1: "Label 1", 2: "Label 2"}
    assert token_budgets == [512, 512, 512]


_CONFIG_ERROR_CASES = {
    "missing_api_key": ("gemini", {}),
    "unknown_backend": ("no-such-backend", {}),
    "missing_azure_endpoint": ("azure", {"AZURE_OPENAI_API_KEY": "test-key"}),
    "metadata_ollama_url": ("ollama", {"OLLAMA_BASE_URL": "http://169.254.169.254/v1"}),
    "invalid_ollama_seed": ("ollama", {"GRAPHIFY_OLLAMA_SEED": "not-a-number"}),
    "malformed_claude_cli_args": ("claude-cli", {"GRAPHIFY_CLAUDE_CLI_ARGS": "--add-dir 'unfinished"}),
}


@pytest.mark.parametrize("case", sorted(_CONFIG_ERROR_CASES))
def test_a_config_error_is_raised_once_not_split_retried(monkeypatch, capsys, case):
    """A config error raised before any request (#6170) is not a parse failure:
    it must reach the caller after one attempt, not be split-retried as
    "still unparseable" (1 + 2 + 4 + 8 = 15 calls for a full batch)."""
    backend, env = _CONFIG_ERROR_CASES[case]
    for name in (
        "GEMINI_API_KEY", "GOOGLE_API_KEY", "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT", "OLLAMA_API_KEY", "OLLAMA_BASE_URL",
        "OLLAMA_HOST", "GRAPHIFY_OLLAMA_SEED", "GRAPHIFY_CLAUDE_CLI_ARGS",
    ):
        monkeypatch.delenv(name, raising=False)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    # claude-cli: find a fake binary, and fail loudly if anything is run.
    monkeypatch.setattr("shutil.which", lambda name: f"/fake/bin/{name}")
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **k: pytest.fail("no subprocess may run for a config error"),
    )
    real_call_llm = llm_mod._call_llm
    calls = {"n": 0}

    def counting_call_llm(prompt: str, **kwargs) -> str:
        calls["n"] += 1
        return real_call_llm(prompt, **kwargs)

    monkeypatch.setattr(llm_mod, "_call_llm", counting_call_llm)
    cids = list(range(1, 17))

    with pytest.raises(ValueError):
        llm_mod._label_batch_with_retry(
            cids, [f"Community {cid}: node_{cid}" for cid in cids],
            backend=backend, model=None,
        )

    assert calls["n"] == 1
    assert "still unparseable" not in capsys.readouterr().err


def test_a_config_error_in_a_retried_half_is_not_swallowed(monkeypatch):
    """A config error raised by a retried half propagates as it is; it is not
    collected as that half's parse failure (#6170)."""
    calls = {"n": 0}

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        calls["n"] += 1
        if calls["n"] == 1:
            return "{this is not valid json, missing quotes"
        raise llm_mod._BackendConfigError("No API key for backend 'gemini'.")

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    with pytest.raises(llm_mod._BackendConfigError):
        llm_mod._label_batch_with_retry(
            [1, 2, 3, 4], [f"Community {cid}: node_{cid}" for cid in (1, 2, 3, 4)],
            backend="gemini", model=None,
        )

    assert calls["n"] == 2


def test_an_error_after_a_request_is_still_split_retried(monkeypatch):
    """Only config errors skip the retry: a plain ValueError raised after a
    request (an empty or filtered reply) still splits the batch (#6170)."""
    prompts: list[list[int]] = []

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        cids = [int(m) for m in re.findall(r"Community (\d+):", prompt)]
        prompts.append(cids)
        if len(prompts) == 1:
            raise ValueError("LLM returned empty or filtered response")
        return json.dumps({str(cid): f"Label {cid}" for cid in cids})

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)

    result = llm_mod._label_batch_with_retry(
        [1, 2, 3, 4], [f"Community {cid}: node_{cid}" for cid in (1, 2, 3, 4)],
        backend="gemini", model=None,
    )

    assert result == {cid: f"Label {cid}" for cid in (1, 2, 3, 4)}
    assert prompts == [[1, 2, 3, 4], [1, 2], [3, 4]]
