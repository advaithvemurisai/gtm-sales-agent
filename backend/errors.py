def _status(error: Exception) -> int | None:
    status = getattr(error, "status_code", getattr(error, "status", None))
    response = getattr(error, "response", None)
    return status if status is not None else getattr(response, "status_code", None)


def is_billing_error(error: Exception) -> bool:
    """Identify provider failures caused by an exhausted balance or plan quota (retrying won't help soon).

    402 is a billing failure; Anthropic reports a used-up balance as "credit balance is too low"; Tavily uses
    432/433 for plan and usage limits; a 429 that mentions quota is a used-up allowance (the SDK has already retried
    transient rate limits by the time it surfaces).
    """
    status = _status(error)
    message = str(error).lower()
    mentions_billing = any(term in message for term in ("credit balance", "insufficient credits", "billing"))
    mentions_quota = any(term in message for term in ("quota", "resource_exhausted", "resource exhausted"))
    return status in (402, 432, 433) or mentions_billing or (status == 429 and mentions_quota)

