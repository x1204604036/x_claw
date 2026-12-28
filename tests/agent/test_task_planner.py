import asyncio
from x_claw.agent.planner import parse_plan, parse_review


async def check_task_planner():
    plan = parse_plan('{"goal":"吃什么","deliverables":["具体菜式"],"constraints":[],"assumptions":[],"gaps":[],"mode":"direct"}')
    assert plan['mode'] == 'direct' and not plan['gaps']
    assert parse_plan('```json\n{"goal":"吃什么","deliverables":[],"constraints":[],"assumptions":[],"gaps":[],"mode":"direct"}\n```')['mode'] == 'direct'
    for raw in ('{}', 'not json', '{"goal": "x", "mode": "execute"}'):
        try:
            parse_plan(raw)
        except ValueError:
            pass
        else:
            raise AssertionError('invalid plan accepted')
    assert parse_review('{"decision":"continue","gaps":[]}')['decision'] == 'continue'
    try:
        parse_review('{"decision":"continue","gaps":[],"max_search_calls":999}')
    except ValueError:
        pass
    else:
        raise AssertionError('review cannot grant budgets')
    print('task planner: ok')


if __name__ == '__main__':
    asyncio.run(check_task_planner())
