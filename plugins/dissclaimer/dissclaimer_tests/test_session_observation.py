"""Interpret real SDK snapshot shapes without fabricating absent cost or token usage."""

from __future__ import annotations

import threading
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Final

import pytest
from dissclaimer.agents.openhands import (
    CostObservation,
    OpenHandsAgentConfig,
    OutputLimits,
    RuntimeConfig,
    SubscriptionCredentialSafety,
    usage_record,
)
from dissclaimer.agents.openhands._budget import decide
from dissclaimer.agents.openhands._config import BudgetConfig
from dissclaimer.agents.openhands._finalize import SessionStop
from dissclaimer.agents.openhands._session import OpenHandsSession, _Collection, _observation
from openhands.sdk import ConversationExecutionStatus
from openhands.sdk.event import MessageEvent
from openhands.sdk.llm import Message, TextContent
from openhands.sdk.llm.utils.metrics import Metrics


def _stats(**agents: dict[str, object]) -> dict[str, object]:
    return {"stats": {"usage_to_metrics": agents}}


_FIVE_TOKENS: Final = {"prompt_tokens": 3, "completion_tokens": 2}


@pytest.mark.parametrize(
    ("info", "cost", "tokens"),
    [
        pytest.param({}, None, None, id="no-stats"),
        pytest.param({"stats": None}, None, None, id="null-stats"),
        pytest.param({"stats": "invalid"}, None, None, id="invalid-stats"),
        pytest.param({"stats": {}}, None, None, id="empty-stats"),
        pytest.param(
            _stats(agent={"accumulated_cost": 0.5, "accumulated_token_usage": None}),
            0.5,
            None,
            id="cost-without-token-usage",
        ),
        pytest.param(
            _stats(agent={"accumulated_token_usage": _FIVE_TOKENS}),
            None,
            5,
            id="sdk-default-cost-is-not-observed",
        ),
        pytest.param(
            _stats(
                agent={
                    "accumulated_cost": 0.0,
                    "accumulated_token_usage": {"prompt_tokens": 0, "completion_tokens": 0},
                }
            ),
            0.0,
            0,
            id="reported-zero",
        ),
        pytest.param(
            _stats(
                agent={"accumulated_cost": 0.25, "accumulated_token_usage": _FIVE_TOKENS},
                other={"accumulated_cost": 0.25, "accumulated_token_usage": None},
            ),
            0.5,
            None,
            id="one-metric-without-token-usage",
        ),
    ],
)
def test_a_snapshot_reports_only_the_cost_and_tokens_it_contains(
    info: dict[str, object], cost: float | None, tokens: int | None
) -> None:
    observed = _observation(info, 100.0)
    assert (observed.cost_usd, observed.tokens) == (cost, tokens)


@pytest.mark.parametrize("native_cost", [0.0, 4.0])
def test_subscription_estimate_requires_complete_native_per_call_prices(
    native_cost: float,
) -> None:
    metrics = Metrics(model_name="configured-model")
    metrics.add_response_latency(0.1, response_id="priced-response")
    metrics.add_token_usage(1000, 200, 0, 0, 1000, response_id="priced-response")
    metrics.add_cost(native_cost)
    observed = _observation(
        {
            "execution_status": ConversationExecutionStatus.FINISHED.value,
            "stats": {"usage_to_metrics": {"agent": metrics.get()}},
        },
        100.0,
        billing_mode="subscription",
    )
    usage = usage_record(
        cost_usd=observed.cost_usd,
        tokens=observed.tokens,
        max_cost_usd=None,
        wall_seconds=1.0,
        stop="finished",
        accounting_trusted=True,
        billing_mode="subscription",
    )
    assert usage.accounting == "subscription"
    assert usage.tokens == 1200
    assert usage.cost_usd is None
    assert usage.overshoot_usd is None
    assert usage.native_cost_estimate_usd == native_cost


def test_subscription_sdk_token_defaults_do_not_settle_missing_native_usage() -> None:
    observed = _observation(
        {
            "stats": {
                "usage_to_metrics": {
                    "agent": {
                        "accumulated_cost": 4.0,
                        "accumulated_token_usage": {"prompt_tokens": 1000},
                    }
                }
            }
        },
        100.0,
        billing_mode="subscription",
    )
    usage = usage_record(
        cost_usd=observed.cost_usd,
        tokens=observed.tokens,
        max_cost_usd=None,
        wall_seconds=1.0,
        stop="finished",
        accounting_trusted=True,
        billing_mode="subscription",
    )
    assert usage.accounting == "unknown"
    assert usage.tokens is None
    assert usage.native_cost_estimate_usd is None


def _receipt(
    latencies: tuple[str, ...], usages: tuple[str, ...], costs: tuple[float, ...] = ()
) -> dict[str, Any]:
    """A native SDK metrics receipt; each usage is 3 prompt plus 2 completion tokens."""

    metrics = Metrics(model_name="configured-model")
    for response_id in latencies:
        metrics.add_response_latency(0.1, response_id=response_id)
    for response_id in usages:
        metrics.add_token_usage(3, 2, 0, 0, 1000, response_id=response_id)
    for cost in costs:
        metrics.add_cost(cost)
    return metrics.get()


def _without(receipt: dict[str, Any], *path: str | int) -> dict[str, Any]:
    damaged = deepcopy(receipt)
    parent = damaged
    for key in path[:-1]:
        parent = parent[key]
    del parent[path[-1]]
    return damaged


def _terminal(receipt: dict[str, Any]) -> CostObservation:
    return _observation(
        {
            "execution_status": ConversationExecutionStatus.FINISHED.value,
            "stats": {"usage_to_metrics": {"agent": receipt}},
        },
        100.0,
        billing_mode="subscription",
    )


_ONE: Final = _receipt(("completed-response",), ("completed-response",))
_ONE_PRICED: Final = _receipt(("completed-response",), ("completed-response",), (0.4,))
_TWO: Final = ("first-response", "unpriced-response")


@pytest.mark.parametrize(
    "receipt",
    [
        pytest.param(_receipt(("no-usage",), ()), id="completion-without-usage"),
        pytest.param(
            _receipt(("accounted", "no-usage"), ("accounted",)),
            id="later-completion-without-usage",
        ),
        pytest.param(_without(_ONE, "response_latencies"), id="no-completion-history"),
        pytest.param(_without(_ONE, "token_usages"), id="no-token-history"),
        pytest.param(_without(_ONE, "token_usages", 0, "prompt_tokens"), id="no-prompt-tokens"),
        pytest.param(
            _without(_ONE, "token_usages", 0, "completion_tokens"), id="no-completion-tokens"
        ),
        pytest.param(_receipt(("repeated",) * 2, ("repeated",)), id="repeated-response-id"),
        pytest.param(_receipt(("",), ("",)), id="empty-response-id"),
    ],
)
def test_a_terminal_subscription_receipt_missing_any_calls_usage_has_unknown_tokens(
    receipt: dict[str, Any],
) -> None:
    assert _terminal(receipt).tokens is None


@pytest.mark.parametrize(
    ("receipt", "tokens"),
    [
        pytest.param(_receipt(_TWO, _TWO), 10, id="no-call-priced"),
        pytest.param(_receipt(_TWO, _TWO, (0.4,)), 10, id="second-call-unpriced"),
        *(
            pytest.param({**_ONE_PRICED, "accumulated_cost": cost}, 5, id=f"aggregate-{cost}")
            for cost in (None, float("nan"), float("inf"), -1.0)
        ),
        pytest.param(_without(_ONE_PRICED, "costs"), 5, id="no-price-history"),
        pytest.param(
            _receipt((" opaque / response id ",), (" opaque / response id ",)),
            5,
            id="opaque-response-id",
        ),
    ],
)
def test_a_terminal_subscription_receipt_without_complete_prices_keeps_tokens_only(
    receipt: dict[str, Any], tokens: int
) -> None:
    observed = _terminal(receipt)
    assert (observed.tokens, observed.cost_usd) == (tokens, None)


def test_running_subscription_does_not_race_native_response_history_updates() -> None:
    metrics = Metrics(model_name="configured-model")
    metrics.add_response_latency(0.1, response_id="updating-response")
    observed = _observation(
        {
            "execution_status": ConversationExecutionStatus.RUNNING.value,
            "stats": {"usage_to_metrics": {"agent": metrics.get()}},
        },
        100.0,
        billing_mode="subscription",
    )
    assert observed.tokens == 0
    assert observed.cost_usd is None


@pytest.mark.parametrize(
    "status",
    [
        ConversationExecutionStatus.PAUSED.value,
        ConversationExecutionStatus.ERROR.value,
    ],
)
@pytest.mark.parametrize("previous_tokens", [0, 5])
def test_receiptless_native_end_keeps_observed_tokens_but_not_complete_accounting(
    status: str, previous_tokens: int
) -> None:
    metrics = Metrics(model_name="configured-model")
    if previous_tokens:
        metrics.add_response_latency(0.1, response_id="previous-complete-response")
        metrics.add_token_usage(3, 2, 0, 0, 1000, response_id="previous-complete-response")
    observed = _observation(
        {"execution_status": status, "stats": {"usage_to_metrics": {"agent": metrics.get()}}},
        100.0,
        billing_mode="subscription",
    )
    decision = decide(
        BudgetConfig(),
        now=100.0,
        started_at=90.0,
        latest=observed,
        previous=None,
        cancel_requested=False,
        billing_mode="subscription",
    )
    recorded = usage_record(
        cost_usd=observed.cost_usd,
        tokens=observed.tokens,
        max_cost_usd=None,
        wall_seconds=10.0,
        stop="accounting_failed",
        accounting_trusted=decision.accounting == "subscription",
        billing_mode="subscription",
    )
    assert decision.stop
    assert recorded.accounting == "unknown"
    assert recorded.tokens == previous_tokens


@pytest.mark.parametrize("event_view", ["single_request", "recovered_request", "unavailable"])
def test_native_recovery_prevents_certifying_only_later_token_receipts(event_view: str) -> None:
    metrics = Metrics(model_name="configured-model")
    metrics.add_response_latency(0.1, response_id="completed-response")
    metrics.add_token_usage(3, 2, 0, 0, 1000, response_id="completed-response")
    metrics.add_cost(0.4)
    observed = _observation(
        {
            "execution_status": ConversationExecutionStatus.FINISHED.value,
            "stats": {"usage_to_metrics": {"agent": metrics.get()}},
        },
        100.0,
        billing_mode="subscription",
    )
    events = [
        MessageEvent(
            source="user",
            llm_message=Message(role="user", content=[TextContent(text="Initial task")]),
        )
    ]
    if event_view == "recovered_request":
        events.append(
            MessageEvent(
                source="user",
                llm_message=Message(
                    role="user", content=[TextContent(text="Native agent recovery")]
                ),
            )
        )
    with TemporaryDirectory() as temporary:
        root = Path(temporary)
        config = OpenHandsAgentConfig(
            runtime=RuntimeConfig(server_image=f"example/agent@sha256:{'a' * 64}"),
            output_limits=OutputLimits(
                max_report_bytes=100_000,
                max_archive_bytes=200_000,
                max_support_bytes=100_000,
                max_support_files=10,
            ),
            budget=BudgetConfig(max_cost_usd=None),
            credential_safety=SubscriptionCredentialSafety(
                exposure_acknowledged=True,
                key_identifier="subscription",
                subscription_base_url="https://example.test/coding",
                quota_evidence="Subscription quota, no metered fallback",
                quota_reset_period="five hours",
            ),
        )
        with OpenHandsSession(
            config,
            ara_path=root,
            run_directory=root,
            staging=root,
            cancel=threading.Event(),
            forbidden=(),
        ) as session:
            collection = _Collection()
            if event_view != "unavailable":
                collection.offer(session._snapshot(events), "cached")
            selection = collection.select()
            stop, final = session._collected_stop(
                SessionStop(kind="finished", accounting="subscription", detail=""),
                observed,
                selection,
            )
        assert final is not None
        recorded = usage_record(
            cost_usd=final.cost_usd,
            tokens=final.tokens,
            max_cost_usd=None,
            wall_seconds=10.0,
            stop=stop.kind,
            accounting_trusted=stop.accounting == "subscription",
            billing_mode="subscription",
        )
        assert recorded.tokens == 5
        if event_view == "recovered_request":
            assert recorded.accounting == "unknown"
            assert recorded.stop == "accounting_failed"
            assert final.cost_usd is None
        else:
            assert recorded.accounting == "subscription"
            assert recorded.stop == "finished"
