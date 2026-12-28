"""Deterministic execution boundaries, independent of model cooperation."""
import json
from x_claw.agent.controller import TaskController
from x_claw.agent.task_state import blank_state
from x_claw.config.settings import TaskConfig


def check_task_controller():
    controller = TaskController(TaskConfig(max_search_calls=2))
    state = blank_state('help me')
    action = {'name': 'web_search', 'arguments': {'query': 'jobs'}}
    assert controller.before_action(state, action)['decision'] == 'allow'
    event = dict(action, id='1', result=json.dumps({'results': [{'url': 'https://a', 'content': 'skills'}]}))
    controller.observe(state, [event])
    controller.observe(state, [event])
    assert state['search_calls'] == 1 and len(state['evidence']) == 1
    assert controller.before_action(state, action)['decision'] == 'block'
    controller.observe(state, [dict(event, id='2', arguments={'query': 'other'})])
    assert controller.before_action(state, {'name': 'read_webpage', 'arguments': {'url': 'https://b'}})['decision'] == 'finalize'
    assert not controller.apply_review(state, {'gaps': [{'id': 'g', 'status': 'resolved', 'evidence_ids': ['invented']}], 'decision': 'continue'})
    assert state['search_calls'] == 2
    normal = blank_state('research')
    for _ in range(3):
        normal['phase'] = 'review'
        assert controller.apply_review(normal, {'decision': 'continue', 'gaps': []})
        assert normal['phase'] == 'execute' and normal['replans'] == 0
    normal['phase'] = 'review'
    controller.apply_review(normal, {'decision': 'replan', 'strategy': '改查官方招聘页', 'gaps': []})
    assert normal['replans'] == 1 and normal['strategy'] == '改查官方招聘页'
    clock = blank_state('tomorrow')
    controller.observe(clock, [dict(id='clock:1', name='current_time', arguments={}, result='{"iso":"2026-12-28T12:00:00+08:00"}')])
    assert '2026-12-28' in clock['evidence'][0]['excerpt']
    assert json.loads(json.dumps(state)) == state
    print('task controller: ok')


if __name__ == '__main__':
    check_task_controller()
