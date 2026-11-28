from helix.agent.loop import public_llm_error
from helix.agent.providers.base import FatalLLMError, TransientLLMError


def test_daily_quota_message_hides_provider_text() -> None:
    exc = TransientLLMError(
        "Error code: 429 - Rate limit reached for model `m` in organization `org_secret123` "
        "on tokens per day (TPD): Limit 200000"
    )
    msg = public_llm_error(exc)
    assert "org_" not in msg
    assert "daily" in msg


def test_short_rate_limit_message() -> None:
    msg = public_llm_error(TransientLLMError("Error code: 429 - rate limit, tokens per minute"))
    assert "rate-limiting" in msg


def test_other_errors_only_expose_class_name() -> None:
    msg = public_llm_error(FatalLLMError("invalid api key sk-abc for org_x"))
    assert msg == "The LLM provider returned an error (FatalLLMError)."
