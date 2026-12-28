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


def test_label_batch_does_not_retry_missing_api_key(monkeypatch):
    """#6170: a missing API key is a configuration error, not a parse failure.

    ``_call_llm`` raises before any request is sent. The labeling retry used
    to catch that as an unparseable reply and bisect the batch, re-issuing the
    doomed call up to ``2**(max_depth+1) - 1`` times (15 at the default depth)
    and printing a misleading "still unparseable" line for each leaf.
    """
    for var in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    calls = {"n": 0}
    real_call_llm = llm_mod._call_llm

    def counting_call_llm(prompt: str, **kwargs) -> str:
        calls["n"] += 1
        return real_call_llm(prompt, **kwargs)

    monkeypatch.setattr(llm_mod, "_call_llm", counting_call_llm)
    monkeypatch.setattr(llm_mod, "_get_backend_api_key", lambda _backend: "")

    batch_cids = [1, 2, 3, 4, 5, 6, 7, 8]
    batch_lines = [f"Community {cid}: node_{cid}" for cid in batch_cids]
    with pytest.raises(llm_mod.LLMConfigError, match="No API key"):
        llm_mod._label_batch_with_retry(
            batch_cids, batch_lines, backend="gemini", model=None,
        )
    assert calls["n"] == 1


def test_label_communities_stops_on_missing_api_key(monkeypatch, capsys):
    """#6170: a config error aborts labeling instead of failing every batch."""
    calls = {"n": 0}

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        calls["n"] += 1
        raise llm_mod.LLMConfigError("No API key for backend 'gemini'.")

    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)
    communities = {cid: [f"n{cid}"] for cid in range(6)}
    import networkx as nx

    G = nx.Graph()
    for cid in communities:
        G.add_node(f"n{cid}", label=f"node_{cid}")
    with pytest.raises(llm_mod.LLMConfigError):
        llm_mod.label_communities(
            G, communities, backend="gemini", batch_size=2, max_concurrency=1,
        )
    assert calls["n"] == 1
    assert "unparseable" not in capsys.readouterr().err


def test_label_communities_parallel_cancels_queued_batches_on_config_error(monkeypatch):
    """#6170: with parallel workers, a config error must not run queued batches.

    Every batch is submitted to the pool up front, and leaving the executor
    waits for queued work, so without cancelling them each remaining batch
    repeats the doomed key check before the error reaches the caller.

    Synchronised rather than timed: every call after the first blocks until
    label_communities has called cancel() on all of its futures, so neither
    worker can pick up a queued batch before the cancellation, however the
    threads are scheduled.
    """
    import concurrent.futures
    import threading

    import networkx as nx

    n_batches = 8
    lock = threading.Lock()
    calls = {"n": 0}
    cancels = {"n": 0}
    all_cancelled = threading.Event()
    real_cancel = concurrent.futures.Future.cancel

    def counting_cancel(self):
        result = real_cancel(self)
        with lock:
            cancels["n"] += 1
            if cancels["n"] >= n_batches:
                all_cancelled.set()
        return result

    def fake_call_llm(prompt: str, **_kwargs) -> str:
        with lock:
            calls["n"] += 1
            first = calls["n"] == 1
        if not first:
            # Hold this worker until every future has been cancelled. The
            # timeout only bounds the run without the fix, where nothing is
            # ever cancelled.
            all_cancelled.wait(timeout=2)
        raise llm_mod.LLMConfigError("No API key for backend 'gemini'.")

    monkeypatch.setattr(concurrent.futures.Future, "cancel", counting_cancel)
    monkeypatch.setattr(llm_mod, "_call_llm", fake_call_llm)
    communities = {cid: [f"n{cid}"] for cid in range(n_batches)}
    G = nx.Graph()
    for cid in communities:
        G.add_node(f"n{cid}", label=f"node_{cid}")
    with pytest.raises(llm_mod.LLMConfigError):
        llm_mod.label_communities(
            G, communities, backend="gemini", batch_size=1, max_concurrency=2,
        )
    # Before the fix all 8 batches ran. Now only batches already running when
    # the error arrives are called: the failed one, plus at most one held
    # batch per worker. The rest are cancelled before they start.
    assert all_cancelled.is_set()
    assert calls["n"] <= 3


def test_label_batch_does_not_retry_a_refused_ollama_base_url(monkeypatch):
    """A link-local/metadata OLLAMA_BASE_URL is refused before any request is
    sent, so it is a configuration error, not an unparseable reply: one call,
    no split-retry, and LLMConfigError (still a ValueError) reaches the caller.
    """
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://169.254.169.254/v1")
    monkeypatch.setattr(llm_mod, "_get_backend_api_key", lambda _backend: "")
    calls = {"n": 0}
    real_call_llm = llm_mod._call_llm

    def counting_call_llm(prompt: str, **kwargs) -> str:
        calls["n"] += 1
        return real_call_llm(prompt, **kwargs)

    monkeypatch.setattr(llm_mod, "_call_llm", counting_call_llm)
    batch_cids = [1, 2, 3, 4, 5, 6, 7, 8]
    batch_lines = [f"Community {cid}: node_{cid}" for cid in batch_cids]
    with pytest.raises(llm_mod.LLMConfigError, match="link-local/metadata"):
        llm_mod._label_batch_with_retry(
            batch_cids, batch_lines, backend="ollama", model=None,
        )
    assert calls["n"] == 1
