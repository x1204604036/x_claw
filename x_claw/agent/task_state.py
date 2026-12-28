"""JSON checkpoint state for goal-directed tool execution."""


def blank_state(request: str) -> dict:
    return dict(version=1, original_request=request, goal=request, deliverables=[],
                constraints=[], assumptions=[], gaps=[], phase='plan', plan_attempts=0,
                review_attempts=0, search_calls=0, stale_rounds=0, replans=0,
                actions={}, evidence=[], observed=[], stop_reason='', review_due=False)
